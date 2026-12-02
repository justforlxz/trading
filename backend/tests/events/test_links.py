"""提醒里的链接拼装：`base_url` 加路径，四种输入各自拼出什么。

AC6 要求的四种输入：正常值、空 `base_url`、含特殊字符的 `inst_id`、尾部斜杠。拼装
是全项目唯一的入口（Telegram 按钮与浏览器点击跳转都走它），所以这里的断言就是
「点开按钮会到哪个页面」的契约。
"""

from __future__ import annotations

from app.events.sinks.links import normalize_base_url, watchlist_url

BASE_URL = "https://trading.example.invalid"


def test_instrument_alert_links_to_the_detail_page() -> None:
    """正常值：标的进路径，站点地址原样保留。"""

    assert watchlist_url(BASE_URL, "XAAPL-USDT") == f"{BASE_URL}/watchlist/XAAPL-USDT"


def test_empty_base_url_yields_no_link() -> None:
    """空 `base_url` 表示通知不带链接：返回 `None`，调用方据此不传 `reply_markup`。"""

    assert watchlist_url("", "XAAPL-USDT") is None
    assert watchlist_url("   ", "XAAPL-USDT") is None
    assert watchlist_url("", None) is None


def test_inst_id_is_percent_encoded() -> None:
    """含特殊字符的标的标识编码后再进路径，不会截断成另一个地址。"""

    assert watchlist_url(BASE_URL, "XAAPL/USDT") == f"{BASE_URL}/watchlist/XAAPL%2FUSDT"
    assert watchlist_url(BASE_URL, "A B") == f"{BASE_URL}/watchlist/A%20B"
    assert watchlist_url(BASE_URL, "A?b#c") == f"{BASE_URL}/watchlist/A%3Fb%23c"


def test_trailing_slash_is_removed_before_joining() -> None:
    """尾部斜杠去掉再拼：不然会出现 `//watchlist`。"""

    assert watchlist_url(f"{BASE_URL}/", "XAAPL-USDT") == f"{BASE_URL}/watchlist/XAAPL-USDT"
    assert watchlist_url(f"{BASE_URL}///", None) == f"{BASE_URL}/watchlist"
    assert normalize_base_url(f"  {BASE_URL}//  ") == BASE_URL


def test_alert_without_instrument_links_to_the_watchlist_page() -> None:
    """大盘 / 利率类提醒没有标的：指向自选列表页本身，不拼一个空路径段。"""

    assert watchlist_url(BASE_URL, None) == f"{BASE_URL}/watchlist"
    assert watchlist_url(BASE_URL, "   ") == f"{BASE_URL}/watchlist"
