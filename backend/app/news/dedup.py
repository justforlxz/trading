"""新闻去重的三层纯函数：URL 规范化、标题指纹、标题相似度。

三层解决的是三个不同的问题，缺一层就会漏掉一类重复：

1. **URL 规范化**是**硬唯一键**（`news_items.url_canonical`）。跟踪参数（`utm_*` 等）、
   片段（`#...`）与末尾斜杠都会让同一篇文章看起来是两条不同的链接，去掉它们之后同一篇
   文章在不同查询、不同来源下都会收敛到同一个值，重复抓取变成幂等写入。
2. **标题指纹**（`fingerprint`）兜「同一篇文章的不同来源链接」：媒体站点互相转载时
   URL 完全不同，标题却几乎一样。指纹落库，供读侧与排障直接比对。
3. **标题相似度**（`jaccard`）在一轮之内把上面那种「URL 不同、标题相同」的候选收敛成
   一条，并把它命中的全部查询合并到同一条记录上——否则同一篇文章会被当成两条，关联
   表里只剩最后一个关键词。

相似度阈值取 0.85：转载标题通常在末尾加一段自家站点名或删掉一个词，词集合的交并比
仍在 0.85 以上；而同一家公司同一天的两条不同新闻（例如「Q3 财报」与「新发射计划」）
共享的词很少，不会误合并。

全部是纯函数：不发请求、不碰数据库，可以直接断言。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

__all__ = [
    "MAX_URL_LENGTH",
    "TITLE_SIMILARITY_THRESHOLD",
    "canonical_url",
    "fingerprint",
    "jaccard",
    "title_tokens",
]

#: 标题相似度阈值：达到它就视为同一篇文章。
TITLE_SIMILARITY_THRESHOLD = 0.85

#: 规范化 URL 的长度上限。`url_canonical` 上有唯一索引，PostgreSQL 的 btree 项有
#: 大小上限，超长 URL 会让整轮写入失败；超限的候选在入库前被丢弃并记日志。
MAX_URL_LENGTH = 2048

#: 纯跟踪参数：去掉它们不改变「这是哪一篇文章」，只影响来源统计。
_TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "msclkid",
        "ref",
        "ref_src",
        "spm",
        "yclid",
    }
)

#: 词切片：取任意文字系统中「连续的文字或数字」，标点与空白因此被丢弃。
#: `[^\W_]` 而不是 `\w` 是为了排除下划线——它属于标点，不是词的一部分。
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def _is_tracking_param(key: str) -> bool:
    lowered = key.lower()
    return lowered in _TRACKING_PARAMS or lowered.startswith("utm_")


def canonical_url(url: str) -> str:
    """规范化 URL：去跟踪参数、去片段、去末尾斜杠，域名小写。

    路径大小写保留——很多站点的路径是大小写敏感的，统一小写会指到另一个页面。
    无法解析成「有协议 + 有主机」的字符串原样返回（去空白），由调用方决定要不要丢。
    """

    text = (url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return text
    kept = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not _is_tracking_param(key)
    ]
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path.rstrip("/"),
            urlencode(kept),
            "",
        )
    )


def title_tokens(title: str) -> frozenset[str]:
    """标题 → 词集合：小写、去标点、按词切片，去重后用于相似度比较。"""

    return frozenset(_WORD.findall((title or "").lower()))


def jaccard(left: Iterable[str], right: Iterable[str]) -> float:
    """两个词集合的交并比；任一侧为空时给 0（没有可比的内容，不当成同一条）。"""

    left_set = left if isinstance(left, frozenset) else frozenset(left)
    right_set = right if isinstance(right, frozenset) else frozenset(right)
    if not left_set or not right_set:
        return 0.0
    return len(left_set & right_set) / len(left_set | right_set)


def fingerprint(title: str) -> str:
    """标题指纹：词集合排序后取 SHA-1 十六进制，落库供直接比对。

    排序是必需的：同一篇文章的转载标题词序可能不同，指纹必须对词序不敏感。
    """

    tokens = sorted(title_tokens(title))
    return hashlib.sha1(" ".join(tokens).encode("utf-8")).hexdigest()
