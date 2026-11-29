"""K 线回填的后台队列：进程内固定数量的守护线程，进度留在内存。

## 为什么不在请求线程里跑

同样是「回填 K 线」，一年 1d 只要 4 次上游往返，一年 1h 要 90 次、一年 1m 要 5256
次。把回填放进请求线程，后两种必然超时。因此回填一律入队：接口只回答「已受理 +
计划」，进度由 `GET /api/backtests/candle-backfills/{job_id}` 查询。单进程部署没有
独立 worker，队列就是本进程里的一条守护线程。

## 状态留在内存

任务进度是观察窗口，不是业务事实：真正落库的是 K 线本身。进程重启丢掉任务历史，
重发同一份请求会发现缺口已经补齐、`requests` 为 0，不会重复取数。因此不需要为
「进度」新增一张表，也不必和 `data_sync_jobs` 的语义混在一起。

## 注入

`port_factory` 决定连哪个上游，`runner` 决定任务怎么执行。生产是守护线程 + 真实
OKX；测试注入假端口与「就地执行」，让断言落在同一条数据库连接上，不必等线程。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock, Thread
from typing import Literal
from uuid import uuid4

from app.core import MarketDataPort, TradingError
from app.exchange import create_market_data
from app.market import BackfillPlan, run_backfill

__all__ = [
    "DEFAULT_JOB_HISTORY",
    "SHUTDOWN_TIMEOUT_SECONDS",
    "BackfillJobItem",
    "BackfillJobStatus",
    "BackfillJobView",
    "BackfillQueue",
]

BackfillJobStatus = Literal["queued", "running", "succeeded", "failed"]

#: 内存里保留多少个已完成/进行中的任务。进度只是观察窗口，留一屏够用。
DEFAULT_JOB_HISTORY = 32
#: 退出时等待正在执行任务的上限；守护线程超时后随进程退出。
SHUTDOWN_TIMEOUT_SECONDS = 5.0

PortFactory = Callable[[], MarketDataPort]
Runner = Callable[[Callable[[], None]], None]


@dataclass(frozen=True, slots=True)
class BackfillJobItem:
    """一个标的在该任务里的进度。"""

    inst_id: str
    status: str
    bars_needed: int
    requests: int


@dataclass(frozen=True, slots=True)
class BackfillJobView:
    """任务的只读视图：接口直接把它投影成契约模型。

    `total_requests` 是按每页上限折算的估计值（上游一页可能少给几根），`done_requests`
    是已经真正取回的页数。两者都按「次」计，不按根计——一页给几根本来就不保证。
    """

    job_id: str
    status: BackfillJobStatus
    bar: str
    data_source: str
    start: datetime
    end: datetime
    total_bars: int
    total_requests: int
    done_requests: int
    items: tuple[BackfillJobItem, ...]
    error: str | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(slots=True)
class _Job:
    """任务的可变状态；只在队列的锁里读写。"""

    job_id: str
    plan: BackfillPlan
    created_at: datetime
    status: BackfillJobStatus = "queued"
    done_requests: int = 0
    error: str | None = None
    finished_at: datetime | None = None
    item_status: dict[str, str] = field(default_factory=dict)


class BackfillQueue:
    """按提交顺序执行回填任务的进程内队列。"""

    def __init__(
        self,
        *,
        port_factory: PortFactory = create_market_data,
        runner: Runner | None = None,
        history: int = DEFAULT_JOB_HISTORY,
    ) -> None:
        if history < 1:
            raise ValueError("history 必须大于 0")
        self._port_factory = port_factory
        self._runner = runner or self._start_thread
        self._history = history
        self._lock = Lock()
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._threads: list[Thread] = []

    def submit(self, plan: BackfillPlan) -> BackfillJobView:
        """建任务并交给执行方；返回提交那一刻的视图。

        调用方按 `status` 判断：注入就地执行时它已经是 `succeeded`，生产上是
        `queued` 或 `running`。
        """

        job_id = "cb_" + uuid4().hex[:24]
        job = _Job(
            job_id=job_id,
            plan=plan,
            created_at=_now(),
            item_status={item.inst_id: "queued" for item in plan.items},
        )
        with self._lock:
            self._jobs[job_id] = job
            while len(self._jobs) > self._history:
                self._jobs.popitem(last=False)
        self._runner(lambda: self._execute(job_id))
        # 同一把锁、同一个 `_Job` 实例：就地执行的任务这时已经跑完，线程执行的任务
        # 还在排队。两种都如实返回当前状态。
        with self._lock:
            return _view(job)

    def get(self, job_id: str) -> BackfillJobView | None:
        """读一个任务的当前视图；不认识的任务返回 `None`，由接口翻译成 404。"""

        with self._lock:
            job = self._jobs.get(job_id)
            return None if job is None else _view(job)

    def shutdown(self, *, timeout: float = SHUTDOWN_TIMEOUT_SECONDS) -> None:
        """有限等待正在执行的线程退出；线程是守护线程，超时随进程退出。"""

        for thread in list(self._threads):
            thread.join(max(timeout, 0.0))

    def _start_thread(self, task: Callable[[], None]) -> None:
        thread = Thread(target=task, name="trading-backfill", daemon=True)
        self._threads.append(thread)
        thread.start()

    def _execute(self, job_id: str) -> None:
        """跑一个任务：只在开始时取一次上游端口，结束时一定关掉。"""

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = "running"

        def pager(owner: str, done: int) -> None:
            self._on_page(job_id, owner, done)

        port: MarketDataPort | None = None
        try:
            port = self._port_factory()
            result = run_backfill(job.plan, port, on_page=pager)
        except Exception as exc:
            # 任何失败都要变成任务状态：线程里抛出去就没人看见了。
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.status = "failed"
                    job.error = _error_text(exc)
                    job.finished_at = _now()
                    for name in job.item_status:
                        if job.item_status[name] != "succeeded":
                            job.item_status[name] = "failed"
        else:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.status = "succeeded"
                    # 用实际取回的页数收尾，而不是把估计值抄一遍：两者不一致时，
                    # 进度要如实反映真实发生了什么。
                    job.done_requests = result.pages
                    job.finished_at = _now()
                    for item in job.plan.items:
                        job.item_status[item.inst_id] = "succeeded"
        finally:
            if port is not None:
                port.close()

    def _on_page(self, job_id: str, owner: str, done: int) -> None:
        """记一页的实际进度：同时把「正在补哪个标的」标出来。"""

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.done_requests = done
            job.item_status[owner] = "running"


def _view(job: _Job) -> BackfillJobView:
    """把可变状态折成只读视图；调用方必须已持锁。"""

    return BackfillJobView(
        job_id=job.job_id,
        status=job.status,
        bar=job.plan.bar,
        data_source=job.plan.source,
        start=job.plan.start,
        end=job.plan.end,
        total_bars=job.plan.bars_needed,
        total_requests=job.plan.requests,
        done_requests=job.done_requests,
        items=tuple(
            BackfillJobItem(
                inst_id=item.inst_id,
                status=job.item_status.get(item.inst_id, "queued"),
                bars_needed=item.bars_needed,
                requests=item.requests,
            )
            for item in job.plan.items
        ),
        error=job.error,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


def _error_text(exc: Exception) -> str:
    """任务的失败原因：可预期失败用可读文案，其余只留类型名。

    `UpstreamError` 的消息里带着上游路径、errno 与 Python 原文，只适合进日志；
    这个字符串会原样进响应体，因此只取 `public_message`。
    """

    if isinstance(exc, TradingError):
        return exc.public_message or str(exc)
    return type(exc).__name__


def _now() -> datetime:
    """任务时刻：UTC、秒精度（与其余契约时间同口径）。"""

    return datetime.now(UTC).replace(microsecond=0)
