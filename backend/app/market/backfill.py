"""K 线回填：先算缺口，再只补缺口。

回填的成本由上游分页决定：一页最多 100 根，一次请求一次往返。因此「补哪一段」比
「补多少」更要紧——已经落库的区间一页都不再取。算缺口的依据是「该周期应有的
open_time」减「库里已有的 open_time」，不是「首末时间差」：中间停更过一段、
两端都齐的情况，只有逐根比对才看得出来。

## 上限

`MAX_BACKFILL_BARS` 是单个标的一次回填的根数上限。超出的组合不去尝试：一年 1m 是
约 5256 次请求/标的，不是「慢一点」，而是根本跑不完。超限时直接拒绝并说清需要多少
根、上限多少、要多少次请求，让调用方改配置，而不是让它等到超时再猜原因。

## 与同步的关系

真正取数与落库复用 `app.market.sync.sync_candles`：向前分页、只取已收盘、幂等
upsert 都已经在那里。本模块只负责「算出缺哪几段」与「把每一段交给它」。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil

from app.core import Clock, MarketDataPort, SystemClock, ValidationError
from app.instrument import Instrument, okx_source
from app.market.candles import bar_delta, expected_open_times, find_gaps
from app.market.session import day_asset_type
from app.market.sync import (
    MAX_PAGE_LIMIT,
    SyncResult,
    data_range,
    load_candles,
    normalize_bar_or_raise,
    sync_candles,
)

__all__ = [
    "BACKFILL_PAGE_LIMIT",
    "MAX_BACKFILL_BARS",
    "BackfillPlan",
    "BackfillResult",
    "InstrumentBackfill",
    "InstrumentBackfillResult",
    "MissingWindow",
    "candle_source_for",
    "describe_insufficient",
    "plan_backfill",
    "run_backfill",
]

#: 单个标的一次回填允许补的最大根数。取值与 issue 的契约一致：一年 1m 约 52.6 万根，
#: 折约 5256 次请求，属于「不可能跑完」；20000 根折 200 次请求，是后台任务能承受的量级。
MAX_BACKFILL_BARS = 20_000

#: 每页请求的根数，取上游单页上限：同样的根数用最少的往返。
BACKFILL_PAGE_LIMIT = MAX_PAGE_LIMIT


@dataclass(frozen=True, slots=True)
class MissingWindow:
    """一段缺口：`[start, end)` 内应到的 K 线一根都没有。"""

    start: datetime
    end: datetime


@dataclass(frozen=True, slots=True)
class InstrumentBackfill:
    """一个标的在一个区间内的缺口清单与回填成本。

    `expected_bars` 是窗口内该周期**已收盘**的根数（还没收盘的那一根上游不会给，因此
    不算缺口），`cached_bars` 是其中已经落库的根数；`bars_needed` 是两者之差，也等于
    `missing` 各段根数之和。

    `earliest_available` / `latest_available` 取该标的该周期该来源在库里真实的首末
    一根，与「窗口内有没有」无关：窗口全空时它就是「最早可用时间」的答案。
    """

    inst_id: str
    inst_type: str
    asset_type: str
    source: str
    bar: str
    start: datetime
    end: datetime
    expected_bars: int
    cached_bars: int
    missing: tuple[MissingWindow, ...]
    bars_needed: int
    requests: int
    earliest_available: datetime | None
    latest_available: datetime | None

    @property
    def needs_work(self) -> bool:
        """是否还有要补的 K 线。"""

        return self.bars_needed > 0


@dataclass(frozen=True, slots=True)
class BackfillPlan:
    """一次回填请求的计划：所有标的的缺口与总成本。

    `source` 是调用方给的数据源原文（可能是 `okx`）；每个标的真正落库的来源在
    `items[*].source` 里，按标的类别决定。
    """

    bar: str
    source: str
    start: datetime
    end: datetime
    items: tuple[InstrumentBackfill, ...]

    @property
    def bars_needed(self) -> int:
        return sum(item.bars_needed for item in self.items)

    @property
    def requests(self) -> int:
        return sum(item.requests for item in self.items)

    @property
    def needs_work(self) -> bool:
        """有任一标的缺数据时为真；全齐时整次请求不访问上游。"""

        return self.bars_needed > 0


@dataclass(frozen=True, slots=True)
class InstrumentBackfillResult:
    """一个标的回填后的计数，与 `SyncResult` 同口径。"""

    inst_id: str
    inserted: int
    updated: int
    downloaded: int
    pages: int
    skipped_unconfirmed: int


@dataclass(frozen=True, slots=True)
class BackfillResult:
    """一次回填的结果汇总。"""

    items: tuple[InstrumentBackfillResult, ...]

    @property
    def inserted(self) -> int:
        return sum(item.inserted for item in self.items)

    @property
    def updated(self) -> int:
        return sum(item.updated for item in self.items)

    @property
    def pages(self) -> int:
        return sum(item.pages for item in self.items)


def candle_source_for(inst_id: str, inst_type: str, requested: str) -> str:
    """标的真正落库的行情来源。

    `okx` 是「上游名字」，不是 `candles.source` 的取值：库里按标的类别分成
    `okx_spot` / `okx_swap`（来源 `okx_source` 单一真源）。因此 `okx` 按类别展开；
    显式给错类别（给永续填 `okx_spot`）直接判错，否则会写出一份没有任何读取方
    认得的行情。
    """

    expected = okx_source(inst_type)
    if requested == "okx":
        return expected
    if requested != expected:
        raise ValidationError(
            f"标的 {inst_id} 的行情来源是 {expected}, 请求给的是 {requested}; "
            f"现货与永续的 K 线分开存放, 不能混写"
        )
    return requested


def plan_backfill(
    instruments: Sequence[Instrument],
    bar: str,
    start: datetime,
    end: datetime,
    *,
    source: str,
    clock: Clock | None = None,
) -> BackfillPlan:
    """算出这批标的在该区间的缺口清单；超过上限时直接拒绝。

    `[start, end)` 是半开区间，调用方负责把「包含结束日」换算成这个形状。逐根比对
    而不是只看首末：中间停更过一段时首末都齐，只有逐根比对能发现。
    """

    if not instruments:
        raise ValidationError("回填标的不能为空")
    canonical = normalize_bar_or_raise(bar)
    items: list[InstrumentBackfill] = []
    for instrument in instruments:
        resolved = candle_source_for(instrument.symbol, instrument.inst_type, source)
        item = _plan_instrument(instrument, canonical, start, end, source=resolved, clock=clock)
        # 逐标的判上限：第一个超限就停，不必把其余标的的期望网格也枚举一遍（一年 1m
        # 是 52.6 万个时刻，白算两遍只是浪费）。
        _require_within_cap(item)
        items.append(item)
    return BackfillPlan(bar=canonical, source=source, start=start, end=end, items=tuple(items))


def describe_insufficient(
    instrument: Instrument,
    bar: str,
    start: datetime,
    end: datetime,
    *,
    source: str,
    clock: Clock | None = None,
) -> str:
    """「缺哪段、最早可用时间」的可读说明。

    回测跑不动时必须说清是哪个标的、缺多少根、库里最早一根是什么时候——只说
    「没有行情」等于把「没数据」和「没交易」混成一件事。上限不在这里判：说明
    缺口的调用方不是在发起回填。

    `source` 必须是**调用方实际读取的来源**，本函数不再按标的类别替换它：说明里统计
    的来源与刚才查询的来源不是同一份时，就会写出「缺 0 根 … 请先回填」这种既自相
    矛盾、照做又无效的话。`okx` 这类不区分形态的旧来源单独说明，因为它对应的行库里
    一条都没有，让它去回填（回填只写 `okx_spot` / `okx_swap`）永远补不上。
    """

    item = _plan_instrument(instrument, bar, start, end, source=source, clock=clock)
    # `end` 是半开区间的上界，展示时取最后一根 K 线所在的业务日。
    last_day = (item.end - timedelta(seconds=1)).date()
    window = f"{item.start.date()} ~ {last_day}"
    stored = candle_source_for(instrument.symbol, instrument.inst_type, source)
    if stored != source:
        return (
            f"标的 {item.inst_id} 在 {window} 的 {item.bar} {source} K 线一条都没有："
            f"{source} 是不区分形态的旧来源, 行情实际按 {stored} 存放"
            f"（{_availability(item.inst_id, item.bar, stored)}）。"
            f"请把数据源改成 {stored} 后重试"
        )
    if item.expected_bars == 0:
        return (
            f"标的 {item.inst_id} 在 {window} 的 {item.bar} {source} K 线一条都没有："
            f"该区间还没有已收盘的 K 线, 没有可以回测的行情"
            f"（{_availability(item.inst_id, item.bar, item.source)}）"
        )
    if item.missing:
        first = item.missing[0]
        gap = f"第一段缺口 {_iso_z(first.start)} ~ {_iso_z(first.end)}"
    else:
        gap = "窗口内没有缺口"
    return (
        f"标的 {item.inst_id} 在 {window} 的 {item.bar} {item.source} K 线缺 {item.bars_needed} 根"
        f"（{len(item.missing)} 段缺口, {gap}）；"
        f"{_availability(item.inst_id, item.bar, item.source)}。"
        f"请先调用 POST /api/backtests/candle-backfills 回填"
    )


def run_backfill(
    plan: BackfillPlan,
    port: MarketDataPort,
    *,
    on_page: Callable[[str, int], None] | None = None,
) -> BackfillResult:
    """按计划逐段补齐；每段都走 `sync_candles`，不另写一套取数。

    `on_page(标的, 累计页数)` 报的是整次回填已经取回的页数（不是单个标的、也不是
    单段缺口），调用方据此算进度。分段而不是整窗重下，是为了不把已缓存的区间再取一遍。
    """

    results: list[InstrumentBackfillResult] = []
    total_pages = 0

    def pager(owner: str) -> Callable[[int], None]:
        """把「这一次同步取回了几页」折算成整次回填的累计页数。"""

        seen = 0

        def _page(count: int) -> None:
            nonlocal total_pages, seen
            total_pages += count - seen
            seen = count
            if on_page is not None:
                on_page(owner, total_pages)

        return _page

    for item in plan.items:
        inserted = updated = downloaded = pages = skipped = 0
        for window in item.missing:
            result = _sync_window(port, item, window, on_page=pager(item.inst_id))
            inserted += result.inserted
            updated += result.updated
            downloaded += result.downloaded
            pages += result.pages
            skipped += result.skipped_unconfirmed
        results.append(
            InstrumentBackfillResult(
                inst_id=item.inst_id,
                inserted=inserted,
                updated=updated,
                downloaded=downloaded,
                pages=pages,
                skipped_unconfirmed=skipped,
            )
        )
    return BackfillResult(items=tuple(results))


def _sync_window(
    port: MarketDataPort,
    item: InstrumentBackfill,
    window: MissingWindow,
    *,
    on_page: Callable[[int], None] | None,
) -> SyncResult:
    """把一段缺口交给现有的同步实现。"""

    return sync_candles(
        port,
        item.inst_id,
        item.bar,
        window.start,
        window.end,
        inst_type=item.inst_type,
        asset_type=item.asset_type,
        source=item.source,
        page_limit=BACKFILL_PAGE_LIMIT,
        on_page=on_page,
    )


def _plan_instrument(
    instrument: Instrument,
    bar: str,
    start: datetime,
    end: datetime,
    *,
    source: str,
    clock: Clock | None = None,
) -> InstrumentBackfill:
    """单个标的的缺口清单与成本；不判上限，也不解析来源。

    `source` 是**要统计的那一份行情来源**，原样使用：来源该不该按标的类别展开，由调用
    方决定（回填要解析，说明必须描述实际读到的那一份）。
    """

    if start >= end:
        raise ValidationError(f"回填区间起点 {start.isoformat()} 不早于终点 {end.isoformat()}")
    canonical = normalize_bar_or_raise(bar)
    calendar = day_asset_type(instrument.asset_type, source)
    rows = load_candles(
        instrument.symbol,
        canonical,
        start=start,
        end=end,
        source=source,
    )
    present = {row.open_time for row in rows}
    # 只把「已经收盘」的格子算进期望：还没收盘的那一根上游本来就不会给，算成缺口会让
    # 同一份请求永远补不齐、每次都得再打一次上游。`now` 由调用方注入，回测与测试因此
    # 能把「现在」钉在某个时刻。
    step = bar_delta(canonical)
    now = (clock or SystemClock()).now()
    closed = [
        moment
        for moment in expected_open_times(start, end, canonical, calendar)
        if moment + step <= now
    ]
    #: 库里真正落在该网格上的根数。窗口外的旧数据、错位的 K 线不算「已缓存」：
    #: 它们填不上任何一格，算进来只会让缺口看起来比实际小。
    cached = sum(1 for moment in closed if moment in present)
    if closed:
        # 缺口只在「可补的区间」内枚举，上界取最后一格收盘之后。
        fillable_end = min(end, closed[-1] + step)
        # 末段的「缺口结束」是下一根应有的 open_time，可能落在窗口之外；截到上界，
        # 免得回填顺手把请求范围之外的一根也写进库。
        missing = tuple(
            MissingWindow(start=gap[0], end=min(gap[1], fillable_end))
            for gap in find_gaps(sorted(present), start, fillable_end, canonical, calendar)
        )
    else:
        missing = ()
    bars_needed = len(closed) - cached
    bounds = data_range(instrument.symbol, canonical, source=source)
    return InstrumentBackfill(
        inst_id=instrument.symbol,
        inst_type=instrument.inst_type,
        asset_type=instrument.asset_type,
        source=source,
        bar=canonical,
        start=start,
        end=end,
        expected_bars=len(closed),
        cached_bars=cached,
        missing=missing,
        bars_needed=bars_needed,
        requests=_requests(bars_needed),
        earliest_available=None if bounds is None else bounds[0],
        latest_available=None if bounds is None else bounds[1],
    )


def _require_within_cap(item: InstrumentBackfill) -> None:
    """超上限就整批拒绝：分批由调用方决定，不替他挑「先补哪个」。"""

    if item.bars_needed <= MAX_BACKFILL_BARS:
        return
    raise ValidationError(
        f"标的 {item.inst_id} 的 {item.bar} K 线需要回填 {item.bars_needed} 根"
        f"（约 {item.requests} 次上游请求），超过单次回填上限 {MAX_BACKFILL_BARS} 根"
        f"（{_requests(MAX_BACKFILL_BARS)} 次请求）；"
        f"请缩短时间范围、改用更大周期，或按区间分次回填"
    )


def _availability(inst_id: str, bar: str, source: str) -> str:
    """库里该标的名该来源真实的首末一根；没有就直说没有，不外推。"""

    bounds = data_range(inst_id, bar, source=source)
    if bounds is None:
        return f"库里没有该标的的 {bar} {source} K 线"
    return (
        f"库里该标的的 {bar} {source} K 线最早一根是 {_iso_z(bounds[0])}, "
        f"最新一根是 {_iso_z(bounds[1])}"
    )


def _requests(bars: int) -> int:
    """按每页上限折算的上游请求次数。上游可能一页少给几根，这里是最乐观估计。"""

    if bars <= 0:
        return 0
    return ceil(bars / BACKFILL_PAGE_LIMIT)


def _iso_z(value: datetime | None) -> str:
    """对用户展示的时刻：UTC、秒精度、带 `Z`。"""

    if value is None:
        return "无"
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
