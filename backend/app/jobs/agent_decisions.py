"""逐根生成决策的后台队列：进程内守护线程，进度留在内存。

## 为什么不在请求线程里跑

实测单次模型调用 5.19 秒：一批 500 根排在请求线程里就是 40 分钟，HTTP 必然先超时。
因此接口只回答「已受理 + 任务标识」，进度由 `GET /api/agent-decisions/{batch_id}` 查。

## 并行只跨标的

同一标的必须严格按时间顺序（第 i 根依赖前 i-1 根的持仓），不同标的互不依赖。因此这里
把「一个标的」当一个任务交给 `app.jobs.run_tasks`，并发上限取设置里的
`agent.max_concurrency`；单个标的内部永远是串行的。

## 进度是观察窗口，不是业务事实

真正落库的是 `agent_decisions`。任务状态留在内存，进程重启后查不到旧任务——重新提交
同一 `run_key` 时，已生成的行会被逐根跳过（唯一键幂等），进度从 0 快速追到断点。

## 失败不中断

单根的模型调用失败由 `app.agent.generate` 折成 `failed` / `timeout` 行并按 `hold` 继续；
只有「整个标的跑不下去」（例如数据库写失败）才会让该标的失败。整批仍然跑完，结束时
`failed_bars` / `missing_bars` 如实给出，不伪装成完整。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock, Thread
from typing import Literal
from uuid import uuid4

from app.agent import (
    BarOutcome,
    Chat,
    GenerationPlan,
    GenerationPlanItem,
    InstrumentOutcome,
    chat_completion,
    load_agent_config,
    run_instrument,
)
from app.core import TradingError
from app.jobs.queue import run_tasks

__all__ = [
    "DEFAULT_JOB_HISTORY",
    "SHUTDOWN_TIMEOUT_SECONDS",
    "AgentDecisionQueue",
    "GenerationItemView",
    "GenerationJobStatus",
    "GenerationJobView",
]

GenerationJobStatus = Literal["queued", "running", "succeeded", "failed"]

#: 内存里保留多少个任务视图。进度只是观察窗口，留一屏够用。
DEFAULT_JOB_HISTORY = 32
#: 退出时等待正在执行任务的上限；守护线程超时后随进程退出。
SHUTDOWN_TIMEOUT_SECONDS = 5.0

Runner = Callable[[Callable[[], None]], None]


@dataclass(frozen=True, slots=True)
class GenerationItemView:
    """一个标的在该任务里的进度；`generated_bars` 等于已处理根数。"""

    inst_id: str
    run_key: str
    total_bars: int
    status: str
    generated_bars: int
    failed_bars: int
    missing_bars: int
    model_calls: int
    cached_bars: int


@dataclass(frozen=True, slots=True)
class GenerationJobView:
    """任务的只读视图：接口直接把它投影成契约模型。"""

    batch_id: str
    run_key: str
    status: GenerationJobStatus
    bar: str
    start: datetime
    end: datetime
    template_id: str
    template_version: int
    model: str
    total_bars: int
    generated_bars: int
    failed_bars: int
    missing_bars: int
    model_calls: int
    cached_bars: int
    items: tuple[GenerationItemView, ...]
    error: str | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(slots=True)
class _ItemState:
    """单个标的的可变进度；只在队列的锁里读写。"""

    total_bars: int
    status: str = "queued"
    generated_bars: int = 0
    failed_bars: int = 0
    missing_bars: int = 0
    model_calls: int = 0
    cached_bars: int = 0


@dataclass(slots=True)
class _Job:
    batch_id: str
    plan: GenerationPlan
    created_at: datetime
    items: dict[str, _ItemState]
    status: GenerationJobStatus = "queued"
    model: str = ""
    error: str | None = None
    finished_at: datetime | None = None
    errors: list[str] = field(default_factory=list)


class AgentDecisionQueue:
    """按提交顺序执行生成任务的进程内队列。"""

    def __init__(
        self,
        *,
        chat: Chat | None = None,
        runner: Runner | None = None,
        history: int = DEFAULT_JOB_HISTORY,
    ) -> None:
        if history < 1:
            raise ValueError("history 必须大于 0")
        self._chat = chat or chat_completion
        self._runner = runner or self._start_thread
        self._history = history
        self._lock = Lock()
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._threads: list[Thread] = []

    def submit(self, plan: GenerationPlan) -> GenerationJobView:
        """建任务并交给执行方；返回提交那一刻的视图。

        调用方按 `status` 判断：注入就地执行时它已经是 `succeeded` / `failed`，生产上是
        `queued` 或 `running`。
        """

        batch_id = "agj_" + uuid4().hex[:24]
        job = _Job(
            batch_id=batch_id,
            plan=plan,
            created_at=_now(),
            items={item.inst_id: _ItemState(total_bars=len(item.bars)) for item in plan.items},
        )
        # 任务一排进队列就带上模型名：进度视图在「排队中」也该说清用哪个模型。
        job.model = load_agent_config().model
        with self._lock:
            self._jobs[batch_id] = job
            while len(self._jobs) > self._history:
                self._jobs.popitem(last=False)
        self._runner(lambda: self._execute(batch_id))
        # 同一把锁、同一个 `_Job` 实例：就地执行的任务这时已经跑完，线程执行的任务还在
        # 排队。两种都如实返回当前状态。
        with self._lock:
            return _view(job)

    def get(self, batch_id: str) -> GenerationJobView | None:
        """读一个任务的当前视图；不认识的任务返回 `None`，由接口翻译成 404。"""

        with self._lock:
            job = self._jobs.get(batch_id)
            return None if job is None else _view(job)

    def shutdown(self, *, timeout: float = SHUTDOWN_TIMEOUT_SECONDS) -> None:
        """有限等待正在执行的线程退出；线程是守护线程，超时随进程退出。"""

        for thread in list(self._threads):
            thread.join(max(timeout, 0.0))

    def _start_thread(self, task: Callable[[], None]) -> None:
        thread = Thread(target=task, name="trading-agent-decisions", daemon=True)
        self._threads.append(thread)
        thread.start()

    def _execute(self, batch_id: str) -> None:
        """跑一整批：并发上限取设置里的值，一个标的失败不拖垮其余标的。"""

        with self._lock:
            job = self._jobs.get(batch_id)
            if job is None:
                return
            job.status = "running"
            plan = job.plan
        model = ""
        try:
            config = load_agent_config()
            model = config.model
            tasks = [
                (lambda item=item: self._run_item(batch_id, item, plan)) for item in plan.items
            ]
            report = run_tasks(tasks, max_concurrency=config.max_concurrency)
        except Exception as exc:
            # 线程里抛出去就没人看见了：任何失败都要落成任务状态。
            with self._lock:
                job = self._jobs.get(batch_id)
                if job is not None:
                    job.status = "failed"
                    job.error = _error_text(exc)
                    job.finished_at = _now()
                    for state in job.items.values():
                        if state.status == "queued":
                            state.status = "failed"
            return
        with self._lock:
            job = self._jobs.get(batch_id)
            if job is None:
                return
            job.model = model
            for item, outcome in zip(plan.items, report.outcomes, strict=True):
                state = job.items[item.inst_id]
                if outcome.error is not None:
                    state.status = "failed"
                    job.errors.append(f"{item.inst_id}: {outcome.error}")
                else:
                    state.status = "succeeded"
            job.status = "failed" if job.errors else "succeeded"
            job.error = job.errors[0] if job.errors else None
            job.finished_at = _now()

    def _run_item(
        self,
        batch_id: str,
        item: GenerationPlanItem,
        plan: GenerationPlan,
    ) -> InstrumentOutcome:
        """跑一个标的：把每根的进度回调给任务，结束返回计数。"""

        with self._lock:
            job = self._jobs.get(batch_id)
            if job is not None:
                job.items[item.inst_id].status = "running"

        def pager(outcome: BarOutcome) -> None:
            self._on_bar(batch_id, outcome)

        result = run_instrument(item, plan, chat=self._chat, on_bar=pager)
        with self._lock:
            job = self._jobs.get(batch_id)
            if job is not None:
                state = job.items[item.inst_id]
                state.generated_bars = result.generated
                state.failed_bars = result.failed
                state.missing_bars = result.missing
                state.model_calls = result.model_calls
                state.cached_bars = result.cached
        return result

    def _on_bar(self, batch_id: str, outcome: BarOutcome) -> None:
        """记一根的实际进度：已处理根数、失败数、缺失数与模型调用数。"""

        with self._lock:
            job = self._jobs.get(batch_id)
            if job is None:
                return
            state = job.items[outcome.inst_id]
            state.generated_bars += 1
            state.model_calls += int(outcome.called)
            state.cached_bars += int(outcome.cached)
            if outcome.status in ("failed", "timeout"):
                state.failed_bars += 1
            if outcome.status != "ok":
                state.missing_bars += 1


def _view(job: _Job) -> GenerationJobView:
    """把可变状态折成只读视图；调用方必须已持锁。"""

    items = tuple(
        GenerationItemView(
            inst_id=item.inst_id,
            run_key=item.run_key,
            total_bars=job.items[item.inst_id].total_bars,
            status=job.items[item.inst_id].status,
            generated_bars=job.items[item.inst_id].generated_bars,
            failed_bars=job.items[item.inst_id].failed_bars,
            missing_bars=job.items[item.inst_id].missing_bars,
            model_calls=job.items[item.inst_id].model_calls,
            cached_bars=job.items[item.inst_id].cached_bars,
        )
        for item in job.plan.items
    )
    return GenerationJobView(
        batch_id=job.batch_id,
        run_key=job.plan.run_key,
        status=job.status,
        bar=job.plan.bar,
        start=job.plan.start,
        end=job.plan.end,
        template_id=job.plan.template.id,
        template_version=job.plan.template.version,
        model=job.model,
        total_bars=job.plan.total_bars,
        generated_bars=sum(item.generated_bars for item in items),
        failed_bars=sum(item.failed_bars for item in items),
        missing_bars=sum(item.missing_bars for item in items),
        model_calls=sum(item.model_calls for item in items),
        cached_bars=sum(item.cached_bars for item in items),
        items=items,
        error=job.error,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


def _error_text(exc: Exception) -> str:
    """任务的失败原因：可预期失败用可读文案，其余只留类型名。"""

    if isinstance(exc, TradingError):
        return exc.public_message or str(exc)
    return type(exc).__name__


def _now() -> datetime:
    """任务时刻：UTC、秒精度（与其余契约时间同口径）。"""

    return datetime.now(UTC).replace(microsecond=0)
