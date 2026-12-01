"""历史 K 线下载与落库：向前分页、只取已收盘、幂等 upsert。

这一层只做 IO 与事务边界：分页取数、窗口过滤、一次事务写入；
缺口、重复、对齐这些判断复用 `app.market.candles` 的纯函数。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import String, any_, bindparam, func, select, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from app.core import Bar, MarketDataPort, Timeframe, ValidationError
from app.db import session_scope
from app.market.candles import dedupe_sorted, floor_open_time, next_open_time
from app.market.model import BAR_COLUMNS, Candle, bar_from_columns, from_epoch, to_epoch
from app.market.session import day_asset_type
from app.shared import normalize_bar

# 上游单次请求的 K 线上限；`page_limit` 不得超过它，否则适配层直接报错。
MAX_PAGE_LIMIT = 100
DEFAULT_PAGE_LIMIT = MAX_PAGE_LIMIT

# 单条 INSERT 的批量上限：PostgreSQL 单条语句最多 65535 个绑定参数，每行 10 个值
# 约合 6553 行；取 1000 留足余量，保证极大窗口也不会撞上参数上限。
UPSERT_BATCH_SIZE = 1000

#: 上游历史 K 线的保留深度（天）。OKX `history-candles` 对分钟级周期只保留 180 天：
#: 2026-12-01 实测 180 天前的起点仍能取回 100 根，185 天起返回空页。更早的区间提前
#: 拒绝，免得逐页空转到天荒地老。没有登记的周期表示上游没有已知的深度上限。
RETENTION_DAYS: dict[str, int] = {"5m": 180, "15m": 180}


@dataclass(frozen=True, slots=True)
class SyncResult:
    """一次同步的结果：下载了多少、新写入多少、覆盖多少、丢了多少未收盘。"""

    symbol: str
    bar: str
    downloaded: int
    inserted: int
    updated: int
    skipped_unconfirmed: int
    pages: int


@dataclass(frozen=True, slots=True)
class UpsertResult:
    """一次幂等写入的结果。"""

    inserted: int
    updated: int
    skipped_unconfirmed: int


def normalize_bar_or_raise(bar: str) -> str:
    """把周期归一化成规范写法；未知周期按调用方错误处理。"""

    try:
        return normalize_bar(bar)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def require_range(start: datetime, end: datetime) -> None:
    """区间必须是带时区的半开窗口 `[start, end)`，且 `start < end`。"""

    if start.tzinfo is None or end.tzinfo is None:
        raise ValidationError("start/end 必须是带时区的时间")
    if start >= end:
        raise ValidationError(f"start 必须早于 end:{start.isoformat()} >= {end.isoformat()}")


def require_within_retention(bar: str, start: datetime, end: datetime) -> None:
    """超出上游保留深度就提前拒绝，一次上游请求都不发。

    深度按窗口上界 `end` 往前算：生产调用方一律传 `end = now`，因此「180 天前」就是
    真实的保留边界；回填传历史窗口时同一规则退化成「窗口不得长于保留深度」，仍然
    不会逐页空转。没有登记深度的周期（`1d` 能回溯几年）不设上限，不替上游猜。
    """

    canonical = normalize_bar_or_raise(bar)
    days = RETENTION_DAYS.get(canonical)
    if days is None:
        return
    earliest = end - timedelta(days=days)
    if start < earliest:
        raise ValidationError(
            f"{canonical} K 线超出上游保留深度（{days} 天）："
            f"请求起点 {start.isoformat()} 早于最早可用 {earliest.isoformat()}"
        )


def first_open_time(start: datetime, bar: str, asset_type: str) -> datetime:
    """`[start, end)` 窗口里第一个可能的 open_time（对齐到周期边界）。

    日线的边界由 `asset_type` 所属市场的交易时段决定（见 `floor_open_time`）。
    """

    aligned = floor_open_time(start, bar, asset_type)
    return aligned if aligned >= start else next_open_time(aligned, bar, asset_type)


def sync_candles(
    port: MarketDataPort,
    symbol: str,
    bar: str,
    start: datetime,
    end: datetime,
    *,
    inst_type: str,
    asset_type: str,
    source: str,
    page_limit: int = DEFAULT_PAGE_LIMIT,
    on_page: Callable[[int], None] | None = None,
) -> SyncResult:
    """下载 `[start, end)` 的历史 K 线并幂等落库。

    从 `end` 往前翻页，直到覆盖 `start`、上游返回空页、或游标不再前进。
    只把窗口内已收盘的 K 线写进历史表；缺口不补造——缺多少由 `integrity` 报。
    `inst_type` 原样交给行情端口，决定成交量的取列口径。

    日线的窗口按**这批行情所属市场**对齐：`source` 是该端口会写出的 OKX 来源
    （`okx_spot` / `okx_swap`），`asset_type` 是标的所属资产。`okx_*` 来源一律按
    24/7 市场的交易日定界（UTC+8 零点）；代币化股票在 OKX 的日线也按这个日界，
    不能套用美股交易日，否则会把正确的行情判成缺口。

    每取回一页调用一次 `on_page(累计页数)`：回填要知道「跑到哪了」，而一页就是这条
    路径上唯一确定的计量单位（上游一页给几根不保证）。不传回调时没有额外开销。
    """

    canonical = normalize_bar_or_raise(bar)
    require_range(start, end)
    require_within_retention(canonical, start, end)
    if not 1 <= page_limit <= MAX_PAGE_LIMIT:
        raise ValidationError(f"page_limit 必须在 1..{MAX_PAGE_LIMIT} 之间")
    timeframe = Timeframe.parse(canonical)
    window_start = first_open_time(start, canonical, day_asset_type(asset_type, source))

    collected: list[Bar] = []
    cursor = end
    pages = 0
    while True:
        page = port.history_candles(
            symbol, timeframe, inst_type=inst_type, after=cursor, limit=page_limit
        )
        if not page:
            break
        pages += 1
        if on_page is not None:
            on_page(pages)
        collected.extend(candle for candle in page if window_start <= candle.open_time < end)
        earliest = min(candle.open_time for candle in page)
        if earliest <= window_start or earliest >= cursor:
            break
        cursor = earliest

    rows = dedupe_sorted(collected, key=lambda candle: candle.open_time)
    written = upsert_candles(rows)
    return SyncResult(
        symbol=symbol,
        bar=canonical,
        downloaded=len(rows),
        inserted=written.inserted,
        updated=written.updated,
        skipped_unconfirmed=written.skipped_unconfirmed,
        pages=pages,
    )


def upsert_candles(rows: Iterable[Bar]) -> UpsertResult:
    """批量幂等写入：同一主键重复写不新增行，只覆盖价格。

    写入按固定行数切块，避免大窗口一次性撞上 PostgreSQL 的绑定参数上限；
    同一批内的重复主键先合并，计数只按唯一主键算。"""

    prepared: dict[tuple[str, str, int, str], dict[str, Any]] = {}
    skipped = 0
    for candle in rows:
        if not candle.confirm:
            skipped += 1
            continue
        row = Candle.from_bar(candle)
        prepared[(row.symbol, row.bar, row.open_time, row.source)] = {
            "symbol": row.symbol,
            "bar": row.bar,
            "open_time": row.open_time,
            "source": row.source,
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume": row.volume,
            "updated_at": row.updated_at,
            "market_session": row.market_session,
        }
    if not prepared:
        return UpsertResult(inserted=0, updated=0, skipped_unconfirmed=skipped)

    existing: set[tuple[str, str, int, str]] = set()
    with session_scope() as session:
        for batch in _batches(list(prepared.values()), UPSERT_BATCH_SIZE):
            existing |= _existing_keys(session, batch)
            statement = postgresql_insert(Candle).values(batch)
            statement = statement.on_conflict_do_update(
                index_elements=["symbol", "bar", "open_time", "source"],
                set_={
                    "open": statement.excluded.open,
                    "high": statement.excluded.high,
                    "low": statement.excluded.low,
                    "close": statement.excluded.close,
                    "volume": statement.excluded.volume,
                    "updated_at": statement.excluded.updated_at,
                },
            )
            session.execute(statement)

    return UpsertResult(
        inserted=len(prepared) - len(existing),
        updated=len(existing),
        skipped_unconfirmed=skipped,
    )


def _batches(items: Sequence[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    """把待写行切成固定大小的批次。"""

    for offset in range(0, len(items), size):
        yield list(items[offset : offset + size])


def load_candles(
    symbol: str,
    bar: str,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    source: str | None = None,
) -> list[Bar]:
    """按 open_time 升序读出历史 K 线；`start`/`end` 为半开窗口。"""

    canonical = normalize_bar_or_raise(bar)
    if start is not None and end is not None:
        require_range(start, end)
    statement = select(Candle).where(Candle.symbol == symbol, Candle.bar == canonical)
    if start is not None:
        statement = statement.where(Candle.open_time >= to_epoch(start))
    if end is not None:
        statement = statement.where(Candle.open_time < to_epoch(end))
    if source is not None:
        statement = statement.where(Candle.source == source)
    statement = statement.order_by(Candle.open_time)
    with session_scope() as session:
        return [row.to_bar() for row in session.scalars(statement)]


def latest_candle(symbol: str, *, source: str | None = None) -> Bar | None:
    """该标的最近一根已收盘 K 线；表里只有已收盘数据，没有就是 `None`。

    不限定周期：手动持仓要的是「最近一个可信价格」，而不是某一条固定周期的序列。
    同一来源有多个周期时按 `open_time` 取最新；来源由调用方指定，本函数不替调用方
    选择数据来源。
    """

    statement = select(Candle).where(Candle.symbol == symbol)
    if source is not None:
        statement = statement.where(Candle.source == source)
    statement = statement.order_by(Candle.open_time.desc(), Candle.updated_at.desc()).limit(1)
    with session_scope() as session:
        row = session.scalar(statement)
    return None if row is None else row.to_bar()


def latest_open_times(
    symbols: Sequence[str],
    *,
    bars: Sequence[str] | None = None,
) -> dict[tuple[str, str], datetime]:
    """一批标的最新的 `open_time`，键是 `(标的, 周期)`；没有 K 线的键不出现。

    只回答「这条序列停更了没有」，因此只取时刻、不取价格：按 `(symbol, bar)` 聚合
    `MAX(open_time)` 走一次索引就够了，不必把整行读回来再挑最新的那根。

    `bars` 为 `None` 表示不筛周期；给了就只聚合这几条序列。K 线刷新拿它判断谁该补数据
    （见 `app.jobs.candle_refresh`）。
    """

    wanted_symbols = _unique(symbols)
    if not wanted_symbols:
        return {}
    required_bars = None if bars is None else _unique(bars)
    if required_bars is not None and not required_bars:
        return {}
    statement = select(Candle.symbol, Candle.bar, func.max(Candle.open_time)).where(
        Candle.symbol == _symbols_bindparam()
    )
    if required_bars is not None:
        statement = statement.where(Candle.bar.in_(required_bars))
    statement = statement.group_by(Candle.symbol, Candle.bar)
    with session_scope() as session:
        rows = session.execute(statement, {"symbols": wanted_symbols}).all()
    # 时间列存 epoch 秒（整数），出库前换回带时区的时刻，调用方不碰整数时间。
    return {(row[0], row[1]): from_epoch(row[2]) for row in rows}


def load_candles_by_source(
    symbols: Sequence[str],
    bar: str,
    *,
    sources: Sequence[str] | None = None,
) -> dict[tuple[str, str], list[Bar]]:
    """一条 SQL 取回一批标的在 `bar` 上的完整序列，键是 `(标的, 来源)`。

    与 `load_candles` 同一读法：按 `open_time` 升序，不补齐也不裁剪。`sources` 为
    `None` 表示不筛来源；同一标的的不同来源各自成组，绝不合并成一条时间轴——来源是
    行情的一部分，合在一起就无法按来源规则挑序列（见 `candle_sources`）。

    标的清单走绑定参数 `text[]`：写进 `IN (...)` 会让语句文本随标的数膨胀，传数组
    只多一个参数（与 `app.market.service` 的横截面取数同一写法）。
    """

    canonical = normalize_bar_or_raise(bar)
    wanted_symbols = _unique(symbols)
    if not wanted_symbols:
        return {}
    required_sources = None if sources is None else _unique(sources)
    if required_sources is not None and not required_sources:
        return {}
    statement = select(*BAR_COLUMNS).where(
        Candle.symbol == _symbols_bindparam(),
        Candle.bar == canonical,
    )
    if required_sources is not None:
        statement = statement.where(Candle.source.in_(required_sources))
    grouped: dict[tuple[str, str], list[Bar]] = {}
    with session_scope() as session:
        # 先把行取完再换算：结果要按 `(标的, 来源)` 分组，取完再算能让事务尽早结束，
        # 分组本身在事务外做。
        rows = session.execute(
            statement.order_by(Candle.open_time), {"symbols": wanted_symbols}
        ).all()
    for row in rows:
        grouped.setdefault((row.symbol, row.source), []).append(bar_from_columns(row))
    return grouped


def latest_candles_by_source(
    symbols: Sequence[str],
    *,
    sources: Sequence[str] | None = None,
) -> dict[tuple[str, str], Bar]:
    """一条 SQL 取回每个 `(标的, 来源)` 最近一根已收盘 K 线；不限定周期。

    与 `latest_candle` 同一口径：先按 `open_time` 取最新，同一 `open_time` 再按
    `updated_at`。读到的行数与「有数据的键数」同阶，与传入的标的数无关。

    取法用「先物化 `have` 收窄到真有数据的 `(标的, 来源)`，再按组 `LATERAL LIMIT 1`」，
    与 `app.market.service._latest_bars_statement` 同一写法。`DISTINCT ON` 做不到这一点：
    首页一次传入整类标的（实测 547 个）时，等值前缀命中整类的全部周期行（5980 行），
    只能把这些行排序后每组留一行，实测该走法 19.3ms；按组 `LIMIT 1` 走
    `ix_candles_symbol_source_open_time`，取到第一行就在组边界停下，实测 4.0ms。
    两者的返回值逐行相同（由测试钉住）。
    """

    wanted_symbols = _unique(symbols)
    if not wanted_symbols:
        return {}
    required_sources = None if sources is None else _unique(sources)
    if required_sources is not None and not required_sources:
        return {}
    table = Candle.__table__
    narrowed = [table.c.symbol == _symbols_bindparam()]
    if required_sources is not None:
        narrowed.append(table.c.source.in_(required_sources))
    have = (
        select(table.c.symbol, table.c.source)
        .where(*narrowed)
        .distinct()
        .cte("have")
        .prefix_with("MATERIALIZED")
    )
    latest = (
        select(table)
        .where(
            table.c.symbol == have.c.symbol,
            table.c.source == have.c.source,
        )
        .order_by(table.c.open_time.desc(), table.c.updated_at.desc())
        .limit(1)
        .correlate(have)
        .lateral()
    )
    statement = select(*latest.c).select_from(have.join(latest, true()))
    with session_scope() as session:
        rows = session.execute(statement, {"symbols": wanted_symbols}).all()
    return {(row.symbol, row.source): bar_from_columns(row) for row in rows}


def _unique(values: Iterable[str]) -> list[str]:
    """去重并保持顺序：上层重复列出同一标的时不重复取数。"""

    return list(dict.fromkeys(value for value in values if value))


def _symbols_bindparam() -> Any:
    """`text[]` 绑定参数：语句文本不随标的数变化。"""

    return any_(bindparam("symbols", type_=ARRAY(String(64))))


def candle_sources(symbols: Sequence[str], bar: str) -> dict[str, set[str]]:
    """每个标的在该周期落过的来源集合；没有 K 线的标的不出现在结果里。

    来源是行情的一部分：同一标的混存多种来源时，时间轴无法用同一个网格对齐
    （代理日线开在美东 09:30、OKX 日线开在 16:00 UTC），因此相关性、矩阵与时段
    判定都先查这一张表，要求调用方指定来源，绝不静默挑一个。
    """

    canonical = normalize_bar_or_raise(bar)
    if not symbols:
        return {}
    statement = (
        select(Candle.symbol, Candle.source)
        .where(Candle.symbol.in_(list(symbols)), Candle.bar == canonical)
        .distinct()
    )
    found: dict[str, set[str]] = {}
    with session_scope() as session:
        for symbol, source in session.execute(statement):
            found.setdefault(symbol, set()).add(source)
    return found


def data_range(
    symbol: str,
    bar: str,
    *,
    source: str | None = None,
) -> tuple[datetime, datetime] | None:
    """库里真实的首末 K 线 open_time；没有数据返回 `None`，不补齐、不外推。"""

    canonical = normalize_bar_or_raise(bar)
    statement = select(func.min(Candle.open_time), func.max(Candle.open_time)).where(
        Candle.symbol == symbol, Candle.bar == canonical
    )
    if source is not None:
        statement = statement.where(Candle.source == source)
    with session_scope() as session:
        first, last = session.execute(statement).one()
    if first is None:
        return None
    return from_epoch(int(first)), from_epoch(int(last))


def _existing_keys(
    session: Any, prepared: Sequence[dict[str, Any]]
) -> set[tuple[str, str, int, str]]:
    """查出这批行里已经存在的主键，用于区分 inserted / updated。"""

    grouped: dict[tuple[str, str, str], list[int]] = {}
    for row in prepared:
        grouped.setdefault((row["symbol"], row["bar"], row["source"]), []).append(row["open_time"])
    existing: set[tuple[str, str, int, str]] = set()
    for (symbol, bar, source), open_times in grouped.items():
        found = session.scalars(
            select(Candle.open_time).where(
                Candle.symbol == symbol,
                Candle.bar == bar,
                Candle.source == source,
                Candle.open_time.in_(open_times),
            )
        )
        existing.update((symbol, bar, open_time, source) for open_time in found)
    return existing
