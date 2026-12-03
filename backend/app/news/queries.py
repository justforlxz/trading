"""一轮采集要发哪些查询：3 个大盘指数 + 1 个宏观 + 关注列表里的每个标的。

**指数与宏观的查询文本写在代码里**（`MARKET_QUERIES` / `MACRO_QUERY`）：它们是「整条
大盘」的固定观察面，用户不需要在这里做选择，也不该因为设置页少一行就少抓一块。搜索
文本用英文——searxng 的 news 引擎以英文媒体为主，中文查询基本落空。

**标的的查询文本来自标的自身**：主查询用它跨形态的配对键（`product_key`，例如
`AAPL`，现货与永续共享同一个值），别名来自 `settings.data_sources.news.aliases`
（例如 `{"XAAPL-USDT": ["Apple"]}`）。同一篇文章被同一标的的两个关键词命中时，关联
表里是两行、`matched_query` 不同——这是「去重后的条目要保留被哪些查询命中」的实现。

**同一段查询文本命中多个标的时合并成一条查询**：同一产品的现货与永续共享
`product_key`，分两次发同样的请求只会让上游限流更快，还拿回两份一模一样的候选。

纯函数：入参是「标的清单 + 别名表」，不读库也不发请求。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

__all__ = [
    "MACRO_QUERY",
    "MARKET_QUERIES",
    "MAX_QUERY_LENGTH",
    "NewsQuery",
    "build_queries",
]

#: 整条大盘的三个观察面：标普 500 代表大盘、纳指 100 代表成长、费城半导体代表高波动
#: 的板块风向。与 `app/market/indexes.py` 的指数清单一一对应，但那份是行情代码（`^GSPC`），
#: 这里是搜索文本，两者不能混用。
MARKET_QUERIES: tuple[str, ...] = (
    "S&P 500",
    "Nasdaq 100",
    "Philadelphia Semiconductor Index",
)
#: 宏观面的一条：利率决议是影响所有标的的系统性事件，单独一条查询。
MACRO_QUERY = "Federal Reserve interest rate decision"

#: 查询文本的长度上限（`news_instruments.matched_query` 是 `String(200)`）。
MAX_QUERY_LENGTH = 200


@dataclass(frozen=True, slots=True)
class NewsQuery:
    """一条查询，以及它命中后要回填的标的。

    `inst_ids` 为空表示这条查询不对应具体标的（大盘指数与宏观），命中的新闻只入库、
    不产生关联行。
    """

    text: str
    inst_ids: tuple[str, ...]


def _clean(text: str) -> str:
    return " ".join(text.split())[:MAX_QUERY_LENGTH]


def build_queries(
    watched: Sequence[tuple[str, str]],
    aliases: Mapping[str, Sequence[str]],
) -> tuple[NewsQuery, ...]:
    """按「指数 → 宏观 → 关注列表」的顺序展开一轮的查询。

    `watched` 是 `(inst_id, product_key)` 序列，顺序即关注列表顺序（调用方已排序）。
    """

    grouped: dict[str, list[str]] = {text: [] for text in (*MARKET_QUERIES, MACRO_QUERY)}
    for inst_id, product_key in watched:
        texts = [product_key, *aliases.get(inst_id, ())]
        for text in texts:
            cleaned = _clean(text)
            if not cleaned:
                continue
            owners = grouped.setdefault(cleaned, [])
            if inst_id not in owners:
                owners.append(inst_id)
    return tuple(NewsQuery(text=text, inst_ids=tuple(owners)) for text, owners in grouped.items())
