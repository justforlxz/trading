"""三层去重的纯函数：URL 规范化、标题指纹、标题相似度。

期望值全部由「哪两个字符串是同一篇文章」反推，不依赖实现细节的中间值。
"""

from __future__ import annotations

import pytest

from app.news.dedup import (
    TITLE_SIMILARITY_THRESHOLD,
    canonical_url,
    fingerprint,
    jaccard,
    title_tokens,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # 跟踪参数：不影响「这是哪一篇文章」。
        (
            "https://example.com/news/ast?utm_source=brave&utm_medium=news",
            "https://example.com/news/ast",
        ),
        # 片段：锚点只是页面内位置。
        ("https://example.com/news/ast#top", "https://example.com/news/ast"),
        # 末尾斜杠：同一篇文章的两种写法。
        ("https://example.com/news/ast/", "https://example.com/news/ast"),
        # 主机名大小写不敏感，统一小写。
        ("HTTPS://Example.COM/news/ast", "https://example.com/news/ast"),
    ],
)
def test_canonical_url_collapses_same_article(raw: str, expected: str) -> None:
    assert canonical_url(raw) == expected


def test_canonical_url_keeps_path_case() -> None:
    """路径大小写敏感，统一小写会指到另一个页面。"""

    assert canonical_url("https://example.com/News/AST") == "https://example.com/News/AST"


def test_canonical_url_keeps_meaningful_query() -> None:
    """非跟踪参数保留：`?id=42` 常常决定这是哪一篇。"""

    assert (
        canonical_url("https://example.com/a?id=42&utm_campaign=x") == "https://example.com/a?id=42"
    )


def test_canonical_url_passes_through_unparsable() -> None:
    assert canonical_url("  not a url  ") == "not a url"
    assert canonical_url("") == ""


def test_title_tokens_drop_punctuation_and_case() -> None:
    """大小写与标点不参与比较；下划线属于标点。"""

    assert title_tokens("AST SpaceMobile: Q3 Revenue Up!") == title_tokens(
        "ast spacemobile q3 revenue up"
    )
    assert "snake_case" not in title_tokens("snake_case")
    assert title_tokens("snake_case") == {"snake", "case"}


def test_jaccard_is_symmetric_and_bounded() -> None:
    left = title_tokens("ast spacemobile q3 revenue")
    right = title_tokens("ast spacemobile q3 revenue up")

    assert jaccard(left, right) == jaccard(right, left)
    assert jaccard(left, left) == 1.0
    assert 0.0 <= jaccard(left, right) < 1.0


def test_jaccard_of_disjoint_titles_is_zero() -> None:
    assert jaccard(title_tokens("nvidia earnings"), title_tokens("bitcoin breakout")) == 0.0


def test_jaccard_with_empty_side_is_zero() -> None:
    """一侧没有可比内容时不算同一条，否则空标题会把所有新闻合并成一条。"""

    assert jaccard(title_tokens(""), title_tokens("nvidia")) == 0.0
    assert jaccard(title_tokens("nvidia"), title_tokens("")) == 0.0


def test_reposted_title_is_above_threshold() -> None:
    """转载标题在末尾加一段自家站点名：仍然判成同一篇文章。"""

    original = title_tokens("ast spacemobile q3 revenue 42 3 million bluebird launch plan")
    reposted = title_tokens(
        "ast spacemobile q3 revenue 42 3 million bluebird launch plan shattered"
    )

    assert jaccard(original, reposted) >= TITLE_SIMILARITY_THRESHOLD


def test_different_stories_are_below_threshold() -> None:
    """同一家公司同一天的两条不同新闻不能被合并。"""

    earnings = title_tokens("ast spacemobile q3 revenue 42 3 million")
    launch = title_tokens("ast spacemobile bluebird launch schedule slips to march")

    assert jaccard(earnings, launch) < TITLE_SIMILARITY_THRESHOLD


def test_fingerprint_ignores_word_order_and_punctuation() -> None:
    assert fingerprint("AST SpaceMobile: Q3 Revenue") == fingerprint("q3 revenue ast spacemobile")


def test_fingerprint_differs_for_different_titles() -> None:
    assert fingerprint("nvidia earnings") != fingerprint("bitcoin breakout")
