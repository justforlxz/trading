"""新闻配置解析：地址来自设置文档、周期白名单、退避策略与别名收敛。"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.core import ValidationError
from app.news.config import (
    DEFAULT_BACKOFF_INTERVAL,
    DEFAULT_EMPTY_ROUNDS,
    DEFAULT_INTERVAL,
    DEFAULT_RETENTION_DAYS,
    resolve_config,
)
from app.settings import DEFAULT_DATA_SOURCES


def test_settings_defaults_match_news_defaults() -> None:
    """设置文档里的默认值与应用里的常量各写了一份；这条断言保证它们不会各说各话。"""

    news = DEFAULT_DATA_SOURCES["news"]
    assert news["scheduler"]["minute"] == DEFAULT_INTERVAL
    assert news["backoff"]["minute"] == DEFAULT_BACKOFF_INTERVAL
    assert news["backoff"]["empty_rounds"] == DEFAULT_EMPTY_ROUNDS
    assert news["retention_days"] == DEFAULT_RETENTION_DAYS


def test_empty_settings_fall_back_to_defaults() -> None:
    config = resolve_config({})

    assert config.base_url == get_settings().news_searxng_url
    assert config.interval == "10m"
    assert config.interval_seconds == 600
    assert config.backoff_interval == "30m"
    assert config.backoff_seconds == 1800
    assert config.empty_rounds == 3
    assert config.retention_days == 7
    assert config.aliases == {}


def test_address_comes_from_config_and_trailing_slash_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """地址只从 `app/config.py`（环境变量）读：换自建实例的域名不需要发版。"""

    monkeypatch.setenv("NEWS_SEARXNG_URL", "https://search.internal/")
    get_settings.cache_clear()
    try:
        config = resolve_config({})
    finally:
        get_settings.cache_clear()

    assert config.base_url == "https://search.internal"


def test_aliases_are_cleaned_and_deduplicated() -> None:
    config = resolve_config({"news": {"aliases": {"XAAPL-USDT": [" Apple ", "Apple", "", "AAPL"]}}})

    assert config.aliases == {"XAAPL-USDT": ("Apple", "AAPL")}


def test_non_string_alias_entries_are_dropped() -> None:
    """读旧行时不因为一条坏数据让整轮采集停摆。"""

    config = resolve_config({"news": {"aliases": {"XAAPL-USDT": [1, None, "Apple"]}}})

    assert config.aliases == {"XAAPL-USDT": ("Apple",)}


@pytest.mark.parametrize("value", ["searxng.mkacg.com", "ftp://searxng.mkacg.com", ""])
def test_address_must_be_http(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("NEWS_SEARXNG_URL", value)
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError, match="http"):
            resolve_config({})
    finally:
        get_settings.cache_clear()


def test_unknown_interval_is_rejected() -> None:
    with pytest.raises(ValidationError, match="周期"):
        resolve_config({"news": {"scheduler": {"minute": "1m"}}})


def test_unknown_backoff_interval_is_rejected() -> None:
    with pytest.raises(ValidationError, match="退避周期"):
        resolve_config({"news": {"backoff": {"minute": "1h"}}})


@pytest.mark.parametrize("value", [0, -1, "3", 1.5, True])
def test_empty_rounds_must_be_positive_integer(value: object) -> None:
    with pytest.raises(ValidationError, match="退避轮次"):
        resolve_config({"news": {"backoff": {"empty_rounds": value}}})


def test_retention_days_is_configurable() -> None:
    """保留窗口可配：改设置文档即改清理范围，不用发版。"""

    assert resolve_config({"news": {"retention_days": 30}}).retention_days == 30


@pytest.mark.parametrize("value", [0, -1, "7", 7.5, True])
def test_retention_days_must_be_positive_integer(value: object) -> None:
    """给 0 或负数等于「一入库就删」，不是「不清理」，因此拒绝。"""

    with pytest.raises(ValidationError, match="保留天数"):
        resolve_config({"news": {"retention_days": value}})
