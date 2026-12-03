"""进程内的新闻采集状态：这一轮做了什么、下一轮什么时候跑、连空几轮。

只保存「刚刚发生过什么」，不保存新闻本身——新闻在 `news_items` 表里，进程重启后仍然
在。重启后这里清空，健康组件如实显示「尚未运行」，不编造上次成功时间。

**退避看的是「连续多少轮全部落空」**，不是失败次数：`brave` 已经在限流，一轮 9 个查询
全空说明上游这会儿不愿意给数据，继续 10 分钟打一次只会更快被墙。落空轮次达到阈值就
把间隔换成退避间隔（默认 30 分钟），一旦某轮拿回任何结果立即回到正常间隔。

`degraded` 是**算出来的**，不单独存：它就是「落空轮次已达阈值」，因此不会出现「标记
了降级但间隔还是 10 分钟」这种自相矛盾的状态。

锁只有两件事：保证同一时刻只有一轮在跑（`acquire` / `release` 非阻塞），以及所有字段
读写的原子性。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

__all__ = ["NewsRuntime"]


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class RoundFacts:
    """一轮采集结束后要记下的事实；由服务层填，运行时不参与计算。"""

    status: str
    queries: int
    synced: int
    empty: int
    failed: int
    items: int
    associations: int
    pruned: int
    error: str | None


class NewsRuntime:
    """新闻采集的进程内状态；调度器、健康组件与手动入口共用同一份。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self.consecutive_empty_rounds = 0
        self.empty_rounds_threshold = 0
        self.interval_seconds: int | None = None
        self.last_error: str | None = None
        self.last_error_at: datetime | None = None
        self.last_success_at: datetime | None = None
        self.last_run_at: datetime | None = None
        self.next_run_at: datetime | None = None
        self.duration_ms: int | None = None
        self.last_round: RoundFacts | None = None

    def reset(self) -> None:
        """清空全部状态；测试在用例之间调用，生产只在进程启动时为空。"""

        with self._lock:
            self._running = False
            self.consecutive_empty_rounds = 0
            self.empty_rounds_threshold = 0
            self.interval_seconds = None
            self.last_error = None
            self.last_error_at = None
            self.last_success_at = None
            self.last_run_at = None
            self.next_run_at = None
            self.duration_ms = None
            self.last_round = None

    def acquire(self) -> bool:
        """尝试开始一轮；已有一轮在跑时立即返回 `False`，不排队。"""

        with self._lock:
            if self._running:
                return False
            self._running = True
            return True

    def release(self) -> None:
        with self._lock:
            self._running = False

    def plan_next(self, next_run_at: datetime) -> None:
        """登记下次计划运行时刻；启动时先登记，**首次 tick 因此不会立刻打上游**。

        与宏观、美股同一做法：本地起服务与被测试装配时都不该在启动瞬间制造一次外部请求。
        """

        with self._lock:
            self.next_run_at = next_run_at

    def due(self, now: datetime) -> bool:
        """这一轮该不该跑：从未跑过，或已到计划时刻。"""

        with self._lock:
            return self.next_run_at is None or now >= self.next_run_at

    def record_round(
        self,
        *,
        now: datetime,
        duration_ms: int,
        normal_seconds: int,
        backoff_seconds: int,
        empty_rounds_threshold: int,
        facts: RoundFacts,
    ) -> tuple[int, datetime]:
        """记下一轮的结果，返回「（间隔秒数, 下次计划时刻）」。

        落空轮次只在 `status == "empty"` 时累加——失败轮次另有 `last_error` 与健康
        组件的 error 状态，把它也算成落空会让「上游挂了」和「今天没新闻」混成一件事。
        """

        with self._lock:
            self.consecutive_empty_rounds = (
                self.consecutive_empty_rounds + 1 if facts.status == "empty" else 0
            )
            self.empty_rounds_threshold = empty_rounds_threshold
            # 间隔由落空轮次决定，只在这里算一次：标了降级却还在用 10 分钟间隔，
            # 是这类退避实现最常见的自相矛盾。
            self.interval_seconds = (
                backoff_seconds
                if self.consecutive_empty_rounds >= empty_rounds_threshold
                else normal_seconds
            )
            self.last_round = facts
            self.last_run_at = now
            self.next_run_at = now + timedelta(seconds=self.interval_seconds)
            self.duration_ms = duration_ms
            if facts.error is None:
                self.last_error = None
                self.last_error_at = None
                self.last_success_at = now
            else:
                self.last_error = facts.error
                self.last_error_at = now
            return self.interval_seconds, self.next_run_at

    def status(self) -> dict[str, Any]:
        """给健康组件看的快照；全部是 JSON 可序列化值。"""

        with self._lock:
            facts = self.last_round
            return {
                "last_run_at": _iso(self.last_run_at),
                "next_run_at": _iso(self.next_run_at),
                "duration_ms": self.duration_ms,
                "last_success_at": _iso(self.last_success_at),
                "last_error": self.last_error,
                "last_error_at": _iso(self.last_error_at),
                "interval_seconds": self.interval_seconds,
                "consecutive_empty_rounds": self.consecutive_empty_rounds,
                "empty_rounds_threshold": self.empty_rounds_threshold,
                "degraded": self.empty_rounds_threshold > 0
                and self.consecutive_empty_rounds >= self.empty_rounds_threshold,
                "last_round": None
                if facts is None
                else {
                    "status": facts.status,
                    "queries": facts.queries,
                    "synced": facts.synced,
                    "empty": facts.empty,
                    "failed": facts.failed,
                    "items": facts.items,
                    "associations": facts.associations,
                    "pruned": facts.pruned,
                    "error": facts.error,
                },
            }
