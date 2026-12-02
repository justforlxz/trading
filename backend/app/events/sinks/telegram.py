"""Telegram 通道：把告警发到一个聊天里。

只用纯文本，不用 Markdown：转义规则随版本变化，一条报警不该因为标题里有个下划线就发
不出去。正文由 `render.render_message` 统一渲染，与浏览器通道、Webhook 推送的是同一段
文字；超过 Telegram 的上限时由渲染侧截断明细，标的时间保留。

正文之外可以带一行按钮（`reply_markup.inline_keyboard`），地址由 `links.watchlist_url`
拼装：单条提醒给该标的，合并摘要给「打开自选」加前两条。`base_url` 为空时不传
`reply_markup`，消息照常投递——链接是锦上添花，缺了它不该让提醒发不出去。

bot token 只从环境变量 `TELEGRAM_BOT_TOKEN` 读，接口地址只从配置读
（`TELEGRAM_API_BASE`），两者都只出现在请求地址里；失败原因由
`http` 模块统一措辞，永不包含地址，所以令牌不会进投递台账、日志或接口响应。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx

from app.events.sinks.base import DeliveryResult
from app.events.sinks.config import ChannelConfig
from app.events.sinks.digest import DeliveryDigest
from app.events.sinks.http import Sleep, post_json
from app.events.sinks.links import normalize_base_url, watchlist_url
from app.events.sinks.render import render_message

__all__ = ["TelegramSink"]


class TelegramSink:
    """`POST /bot<token>/sendMessage`；token 与 chat_id 都在每次投递时现读。"""

    name = "telegram"

    def __init__(
        self,
        config: Callable[[], ChannelConfig],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._config = config
        self._transport = transport
        self._sleep = sleep

    async def deliver(self, digest: DeliveryDigest) -> DeliveryResult:
        # 配置来自设置表的同步查询：挪到线程里，别占住事件循环。
        config = await asyncio.to_thread(self._config)
        missing = _missing(config)
        if missing:
            return DeliveryResult(self.name, "failed", "未配置：" + "；".join(missing))
        document: dict[str, Any] = {
            "chat_id": config.telegram_chat_id,
            "text": render_message(digest),
            "disable_web_page_preview": True,
        }
        # 没有站点地址就不传 `reply_markup`：Telegram 收到空键盘会报错，而「不带链接」
        # 是允许的配置，不是异常。
        markup = reply_markup(digest, config.base_url)
        if markup is not None:
            document["reply_markup"] = markup
        body = json.dumps(document, ensure_ascii=False).encode("utf-8")
        url = f"{config.telegram_api_base}/bot{config.telegram_bot_token}/sendMessage"
        error = await post_json(
            url,
            content=body,
            headers={"Content-Type": "application/json"},
            transport=self._transport,
            sleep=self._sleep,
        )
        if error is not None:
            return DeliveryResult(self.name, "failed", error)
        return DeliveryResult(self.name, "delivered")


def reply_markup(digest: DeliveryDigest, base_url: str) -> dict[str, Any] | None:
    """消息底下的按钮；没有站点地址时返回 `None`（调用方不传 `reply_markup`）。

    单条提醒给一个指到该标的的按钮；合并摘要先给「打开自选」，再给前两条各一个按钮。
    超出两条的条目不截断正文，只是不再给按钮——正文里的计数已经说明本轮有多少条。
    没有 `inst_id` 的提醒（大盘 / 利率类）拿不到标的按钮，不报错。
    """

    if not normalize_base_url(base_url):
        return None
    if digest.total == 1:
        inst_id = digest.items[0].instrument_id
        url = watchlist_url(base_url, inst_id) if inst_id else None
        if url is None:
            return None
        return {"inline_keyboard": [[_instrument_button(url, inst_id)]]}

    overview = watchlist_url(base_url)
    if overview is None:  # 防御：上面已经确认 `base_url` 非空
        return None
    keyboard: list[list[dict[str, str]]] = [[{"text": "打开自选 ›", "url": overview}]]
    for item in digest.items[:2]:
        # 没有标的的条目拿不到按钮：拼一个空的路径段只会指向自选列表页，和首行重复。
        if not item.instrument_id:
            continue
        url = watchlist_url(base_url, item.instrument_id)
        if url is not None:
            keyboard.append([_instrument_button(url, item.instrument_id)])
    return {"inline_keyboard": keyboard}


def _instrument_button(url: str, inst_id: str) -> dict[str, str]:
    return {"text": f"打开 {inst_id} ›", "url": url}


def _missing(config: ChannelConfig) -> list[str]:
    """缺哪一项就写哪一项：chat_id 是用户能在设置页填的，token 只能由环境变量注入。"""

    missing: list[str] = []
    if not config.telegram_chat_id:
        missing.append("请先在设置页填写 Telegram chat_id")
    if not config.telegram_bot_token:
        missing.append("需要注入 TELEGRAM_BOT_TOKEN 环境变量")
    if not config.telegram_api_base:
        missing.append("需要配置 TELEGRAM_API_BASE")
    return missing
