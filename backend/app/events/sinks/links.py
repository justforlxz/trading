"""提醒里的链接：`base_url` 加路径的唯一拼装点。

Telegram 按钮与浏览器通知的点击跳转指向同一个地址，拼装规则只写在这里，因此可以
直接断言「四种输入各自拼出什么」。`base_url` 为空表示「通知不带链接」：返回 `None`，
调用方据此不传 `reply_markup`、点击回落到首页，都不报错。

地址只从设置文档里的 `notifications.base_url` 读，不从请求头 `Host` 推断：反代后面
的进程看到的 `Host` 未必是用户浏览器里的那个地址。
"""

from __future__ import annotations

from urllib.parse import quote

__all__ = ["WATCHLIST_PATH", "normalize_base_url", "watchlist_url"]

#: 自选页的路径；详情页是它的子路径。
WATCHLIST_PATH = "/watchlist"


def normalize_base_url(value: str) -> str:
    """去掉首尾空白与末尾斜杠；空串仍返回空串。"""

    return value.strip().rstrip("/")


def watchlist_url(base_url: str, inst_id: str | None = None) -> str | None:
    """拼出 `base_url` 下的自选地址；`base_url` 为空时返回 `None`。

    `inst_id` 为空（大盘 / 利率类提醒没有标的）时指向自选列表页本身，不拼一个空的
    路径段。标的标识进 URL 前按 RFC 3986 编码，`XAAPL/USDT` 这类值不会截断路径。
    """

    base = normalize_base_url(base_url)
    if not base:
        return None
    target = (inst_id or "").strip()
    if not target:
        return f"{base}{WATCHLIST_PATH}"
    return f"{base}{WATCHLIST_PATH}/{quote(target, safe='')}"
