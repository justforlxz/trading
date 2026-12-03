"""设置端点：v6 四类设置的唯一 HTTP 出口。

端点只做请求校验与响应组装；持久化、默认值与凭据应用都在 `app.settings` 里。

- `GET /api/settings` 永不返回 API Key 明文，只返回是否已配置与全掩码；
- `PATCH /api/settings` 按分组部分更新，成本与回测默认值不再经 HTTP 暴露；
- 通知通道开关与其余分组一样存在设置文档里，不在仓库里写死；保存后立即应用，
  不用重启进程（`app.events.apply_channels`）；
- 数据源的最后同步时间与失败次数来自 OKX 的 `data_sync_jobs`，不由前端推算；
- Telegram / Webhook 的接收方可读写，`TELEGRAM_BOT_TOKEN` 与 `WEBHOOK_SIGNING_SECRET`
  只读环境变量：响应里只有 `token_configured` / `secret_configured` 两个布尔；
- 测试发送用 `build_channel` 临时构造同一个通道实现投一条测试事件，并把结果写进投递
  台账；「最近投递」读的是同一张表，不做定期清理。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query

from app.api.schemas import (
    ChannelSubscriptionSettings,
    DataSourceSettings,
    DeliveryItem,
    DeliveryListResponse,
    DisplaySettings,
    EquitySchedulerSettings,
    EquitySettings,
    ExecutionSettings,
    MacroSchedulerSettings,
    MacroSeriesSettings,
    MacroSettings,
    NewsBackoffSettings,
    NewsSchedulerSettings,
    NewsSettings,
    NotificationChannelTestRequest,
    NotificationChannelTestResponse,
    NotificationSettings,
    NotificationSubscriptions,
    RiskDefaults,
    SecretSettings,
    SettingsResponse,
    SettingsUpdateRequest,
    TelegramSettings,
    WebhookSettings,
)
from app.config import get_settings as runtime_settings
from app.core import ValidationError
from app.equity import validate_equity_override
from app.events import (
    ChannelConfig,
    DeliveryResult,
    DomainEvent,
    NotificationDeliveryRow,
    apply_channels,
    build_channel,
    config_from_notifications,
    digest_of,
    list_deliveries,
    record_delivery,
    resolve_subscriptions,
)
from app.indicators import list_definitions, validate_params
from app.jobs import OKX_PROVIDER
from app.macro import validate_series_override
from app.market import sync_summary
from app.settings import (
    HOMEPAGE_PINNED_LIMIT,
    SettingsRecord,
    load_settings,
    normalize_homepage_pinned,
    save_settings,
)
from app.watchlist import tracked_instruments

__all__ = ["settings_router"]

logger = logging.getLogger(__name__)

settings_router = APIRouter(tags=["settings"])


@settings_router.get("/settings", response_model=SettingsResponse)
def get_settings_document() -> SettingsResponse:
    """当前设置：显示偏好、风险默认值、执行开关、数据源与密钥状态。"""

    return _response(load_settings())


@settings_router.patch("/settings", response_model=SettingsResponse)
def patch_settings_document(payload: SettingsUpdateRequest) -> SettingsResponse:
    """按分组部分更新；未提交的分组保持原值。"""

    _validate_macro(payload)
    _validate_equity(payload)
    record = save_settings(
        display=_display(payload),
        risk_defaults=None
        if payload.risk_defaults is None
        else payload.risk_defaults.model_dump(mode="json"),
        execution=None if payload.execution is None else payload.execution.model_dump(mode="json"),
        data_sources=None
        if payload.data_sources is None
        else payload.data_sources.model_dump(exclude_unset=True),
        notifications=_notifications(payload),
        api_key=_api_key(payload),
    )
    if payload.notifications is not None and payload.notifications.channels is not None:
        apply_channels(record.notifications.get("channels", []))
    return _response(record)


@settings_router.post(
    "/settings/notifications/test",
    response_model=NotificationChannelTestResponse,
)
async def test_notification_channel(
    payload: NotificationChannelTestRequest,
) -> NotificationChannelTestResponse:
    """用同一个通道实现投一条测试事件，并把这次投递写进台账。"""

    sink = build_channel(payload.channel, config=_config_provider())
    if sink is None:
        raise HTTPException(status_code=404, detail=f"未实现的通道 {payload.channel}")
    digest = digest_of(_test_event())
    if digest is None:  # 防御：测试事件永远是告警，构造失败说明代码被改坏了
        raise HTTPException(status_code=500, detail="测试事件不是告警")
    try:
        result = await sink.deliver(digest)
    except Exception as exc:  # 通道自己抛错也要给出可读结果，不能让设置页 500
        logger.exception("测试发送失败: channel=%s", payload.channel)
        result = DeliveryResult(channel=payload.channel, status="failed", error=str(exc))
    await record_delivery(result)
    return NotificationChannelTestResponse(
        channel=result.channel,
        status=result.status,
        error=result.error,
    )


@settings_router.get(
    "/settings/notifications/deliveries",
    response_model=DeliveryListResponse,
)
def get_notification_deliveries(
    limit: int = Query(20, ge=1, le=100),
) -> DeliveryListResponse:
    """最近若干条投递记录，新的在前。"""

    return DeliveryListResponse(items=[_delivery(row) for row in list_deliveries(limit)])


def _display(payload: SettingsUpdateRequest) -> dict[str, Any] | None:
    """显示分组的部分更新：先校验置顶清单与指标参数，再合并到库中的整组显示偏好。

    置顶清单是唯一需要跨域校验的显示项——元素必须在自选里，所以校验读一次自选。
    指标参数按指标注册表校验（名字、类型与区间），注册表是那份真源。
    其余显示项按提交值覆盖、未提交的保持原值：部分更新不应把颜色方案、默认周期
    之类的已存值重置成默认值。指标参数按指标名逐项合并，只改一个指标不会清掉别的。
    """

    group = payload.display
    if group is None:
        return None
    values = group.model_dump(exclude_none=True, mode="json")
    if "homepage_pinned" in values:
        values["homepage_pinned"] = _pinned_for_save(values["homepage_pinned"])
    stored = load_settings().display
    if "indicator_params" in values:
        values["indicator_params"] = {
            **stored.get("indicator_params", {}),
            **_validated_indicator_params(values["indicator_params"]),
        }
    return {**stored, **values}


def _validated_indicator_params(raw: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按指标注册表校验图表参数，返回补全默认值后的参数表。

    未登记的指标名按请求不合法处理：存进去之后每次画图都会 422，页面再也画不出副图。
    参数名、类型与取值区间交给 `app.indicators` 校验，这里不另写一份取值范围。
    """

    known = {row.name for row in list_definitions()}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ValidationError(f"未登记的指标: {', '.join(unknown)}")
    return {name: dict(validate_params(name, params)) for name, params in raw.items()}


def _pinned_for_save(value: object) -> list[str]:
    """校验提交的置顶清单，再把库里「已不在自选」的项按原位置补回去。

    请求里的数组只能表达**看得见的选择**：元素必须在自选里（否则 400），所以客户端提交
    的只会是弹窗里列出来的那些。而库里可能还留着已从自选删掉的置顶项——读取时它们不显示，
    但绝不能被一次保存顺手删掉（任务要求：加回自选后要能恢复显示）。

    合并按位置进行：已看不见的项留在它原来的位置，其余位置按提交顺序填充，多出来的追加到
    末尾。这样「什么都不改直接保存」写回的数组与库中逐字节相同，用户重新排过顺序时以提交
    的顺序为准。
    """

    available = {instrument.symbol for instrument in tracked_instruments()}
    submitted = normalize_homepage_pinned(value, available=available)
    stored = load_settings().display.get("homepage_pinned")
    stored_items = [
        item
        for item in (stored if isinstance(stored, list) else [])
        if isinstance(item, str) and item
    ]
    hidden = {item for item in stored_items if item not in available}

    remaining = HOMEPAGE_PINNED_LIMIT - len(hidden)
    if len(submitted) > remaining:
        raise ValidationError(
            f"首页置顶最多 {HOMEPAGE_PINNED_LIMIT} 个标的：另有 {len(hidden)} 个已不在自选的"
            f"置顶项会保留，本次最多再选 {remaining} 个"
        )

    queue = list(submitted)
    merged: list[str] = []
    for item in stored_items:
        if item in hidden:
            merged.append(item)  # 看不见的项留在原位
        elif queue:
            merged.append(queue.pop(0))  # 可见的位按提交顺序填充
    merged.extend(queue)  # 新增的置顶项追加到末尾
    return merged


def _notifications(payload: SettingsUpdateRequest) -> dict[str, Any] | None:
    """只提交出来的子项；未提交的子项在 `save_settings` 里保持原值。"""

    group = payload.notifications
    if group is None:
        return None
    values: dict[str, Any] = {}
    if group.channels is not None:
        values["channels"] = list(group.channels)
    if group.base_url is not None:
        values["base_url"] = _base_url_for_save(group.base_url)
    if group.subscriptions is not None:
        # 只带提交出来的通道与字段：未提交的由 `save_settings` 保留库中原值。
        values["subscriptions"] = group.subscriptions.model_dump(mode="json", exclude_none=True)
    if group.telegram is not None:
        values["telegram"] = {"chat_id": group.telegram.chat_id}
    if group.webhook is not None:
        values["webhook"] = {"url": group.webhook.url}
    return values


def _base_url_for_save(value: str) -> str:
    """通知链接地址：空串允许（表示通知不带链接），非空必须是 http 或 https。

    尾部斜杠在这里去掉再存：拼链接时统一补 `/watchlist`，存着斜杠就会拼出 `//watchlist`。
    协议不合法当场 400，与置顶清单的校验同一套错误形状——它不是请求形状错误（422），
    而是用户填了一个用不了的地址。
    """

    url = value.strip().rstrip("/")
    # 用 `urlparse` 而不是字面量前缀：`http:foo` 这种没有 `//` 的写法解析出的 netloc
    # 是空的，拼出来的链接会指到别处，必须一起挡掉。
    parsed = urlparse(url)
    if url and (parsed.scheme not in {"http", "https"} or not parsed.netloc):
        raise ValidationError("通知链接地址必须以 http:// 或 https:// 开头")
    return url


def _api_key(payload: SettingsUpdateRequest) -> str | None:
    if payload.exchange is None or payload.exchange.api_key is None:
        return None
    return payload.exchange.api_key.get_secret_value()


def _notification_settings(record: SettingsRecord) -> NotificationSettings:
    runtime = runtime_settings()
    telegram = record.notifications.get("telegram", {})
    webhook = record.notifications.get("webhook", {})
    return NotificationSettings(
        channels=[str(item) for item in record.notifications.get("channels", [])],
        base_url=str(record.notifications.get("base_url", "")),
        subscriptions=_notification_subscriptions(record),
        telegram=TelegramSettings(
            chat_id=str(telegram.get("chat_id", "")),
            token_configured=bool(runtime.telegram_bot_token.strip()),
        ),
        webhook=WebhookSettings(
            url=str(webhook.get("url", "")),
            secret_configured=bool(runtime.webhook_signing_secret.strip()),
        ),
    )


def _notification_subscriptions(record: SettingsRecord) -> NotificationSubscriptions:
    """生效订阅：设置文档里的值优先，缺项按投递侧的默认值补齐。"""

    resolved = resolve_subscriptions(record.notifications.get("subscriptions"))
    return NotificationSubscriptions(
        **{
            channel: ChannelSubscriptionSettings(
                types=list(subscription.types),
                min_severity=subscription.min_severity,
            )
            for channel, subscription in resolved.items()
        }
    )


def _config_provider() -> Callable[[], ChannelConfig]:
    """通道读取配置的入口：设置查询在投递时执行，由通道挪到线程里，不占事件循环。"""

    def provider() -> ChannelConfig:
        return _channel_config(load_settings())

    return provider


def _channel_config(record: SettingsRecord) -> ChannelConfig:
    """把设置文档与两份环境变量合成通道配置；敏感值只在这里读，不进响应。"""

    runtime = runtime_settings()
    return config_from_notifications(
        record.notifications,
        telegram_bot_token=runtime.telegram_bot_token,
        telegram_api_base=runtime.telegram_api_base,
        webhook_signing_secret=runtime.webhook_signing_secret,
    )


def _test_event() -> DomainEvent:
    """一条明确的测试告警：正文写清是测试，不冒充真实行情。"""

    moment = datetime.now(UTC).replace(microsecond=0)
    return DomainEvent(
        kind="alert",
        inst_id=None,
        payload={
            "rule_id": "settings_test",
            "alert": {
                "id": "al_settings_test",
                "type": "system",
                "severity": "info",
                "title": "测试消息",
                "detail": "来自设置页的测试发送，只用于确认通道是否可用。",
                "instrument_id": None,
                "triggered_at": moment.isoformat(),
            },
        },
        occurred_at=moment,
    )


def _validate_macro(payload: SettingsUpdateRequest) -> None:
    """写侧校验宏观分组的 provider 名；不合法当场 400，并列出该序列可选的值。

    契约层的 `Literal` 已经挡住未登记的名字；这里再按「序列」校验一次——同一个已登记的
    provider 未必适用于某个序列（例如国债只有财政部官方源）。校验推迟到读配置时，写入
    会先返回成功，之后首页整体报错、调度器每轮空转。
    """

    if payload.data_sources is None or payload.data_sources.macro is None:
        return
    series = payload.data_sources.macro.series or {}
    validate_series_override(
        {series_id: entry.model_dump(exclude_none=True) for series_id, entry in series.items()}
    )


def _validate_equity(payload: SettingsUpdateRequest) -> None:
    """写侧校验美股分组：provider 名与标的清单不合法当场 400。

    契约层的 `Literal` 已经挡住未登记的名字；这里再按「标的」校验一次——空的清单与
    带空白的代码能存进设置文档，但下一次读配置时首页美股区整体报错、调度器每轮空转。
    """

    if payload.data_sources is None or payload.data_sources.equity is None:
        return
    group = payload.data_sources.equity
    validate_equity_override(provider=group.provider, symbols=group.symbols)


def _equity_settings(record: SettingsRecord) -> EquitySettings:
    """美股分组 → 契约模型；上游地址留在服务端，不经 HTTP 暴露。"""

    equity = record.data_sources.get("equity")
    equity = equity if isinstance(equity, dict) else {}
    provider = equity.get("provider")
    symbols = equity.get("symbols")
    scheduler = equity.get("scheduler")
    interval = scheduler.get("minute") if isinstance(scheduler, dict) else None
    return EquitySettings(
        provider=provider if isinstance(provider, str) else "",
        symbols=[item for item in symbols if isinstance(item, str)]
        if isinstance(symbols, list)
        else [],
        scheduler=EquitySchedulerSettings(minute=interval if isinstance(interval, str) else "1m"),
    )


def _macro_settings(record: SettingsRecord) -> MacroSettings:
    """宏观分组 → 契约模型；只暴露序列→provider 与调度周期，上游地址留在服务端。"""

    macro = record.data_sources.get("macro")
    macro = macro if isinstance(macro, dict) else {}
    raw_series = macro.get("series")
    raw_series = raw_series if isinstance(raw_series, dict) else {}
    series = {
        series_id: MacroSeriesSettings(
            minute=None if not isinstance(entry, dict) else entry.get("minute"),
            daily=None if not isinstance(entry, dict) else entry.get("daily"),
        )
        for series_id, entry in raw_series.items()
        if isinstance(series_id, str)
    }
    scheduler = macro.get("scheduler")
    interval = scheduler.get("minute") if isinstance(scheduler, dict) else None
    return MacroSettings(
        series=series,
        scheduler=MacroSchedulerSettings(minute=interval if isinstance(interval, str) else "1m"),
    )


def _news_settings(record: SettingsRecord) -> NewsSettings:
    """新闻分组 → 契约模型；searxng 地址留在服务端，不经 HTTP 暴露。"""

    news = record.data_sources.get("news")
    news = news if isinstance(news, dict) else {}
    scheduler = news.get("scheduler")
    backoff = news.get("backoff")
    backoff = backoff if isinstance(backoff, dict) else {}
    aliases = news.get("aliases")
    interval = scheduler.get("minute") if isinstance(scheduler, dict) else None
    backoff_interval = backoff.get("minute")
    empty_rounds = backoff.get("empty_rounds")
    retention_days = news.get("retention_days")
    return NewsSettings(
        scheduler=NewsSchedulerSettings(minute=interval if isinstance(interval, str) else "10m"),
        backoff=NewsBackoffSettings(
            empty_rounds=empty_rounds
            if isinstance(empty_rounds, int) and not isinstance(empty_rounds, bool)
            else 3,
            minute=backoff_interval if isinstance(backoff_interval, str) else "30m",
        ),
        retention_days=retention_days
        if isinstance(retention_days, int) and not isinstance(retention_days, bool)
        else 7,
        aliases={
            inst_id: [item for item in texts if isinstance(item, str)]
            for inst_id, texts in aliases.items()
            if isinstance(inst_id, str) and isinstance(texts, list)
        }
        if isinstance(aliases, dict)
        else {},
    )


def _delivery(row: NotificationDeliveryRow) -> DeliveryItem:
    return DeliveryItem(
        id=row.id,
        channel=row.channel,
        alert_id=row.alert_id,
        status=row.status,
        error=row.error,
        created_at=row.created_at,
    )


def _response(record: SettingsRecord) -> SettingsResponse:
    last_sync_at, failure_count = sync_summary(OKX_PROVIDER)
    return SettingsResponse(
        display=DisplaySettings(**record.display),
        risk_defaults=RiskDefaults(**record.risk_defaults),
        execution=ExecutionSettings(**record.execution),
        data_sources=DataSourceSettings(
            subscribed_instruments=list(record.data_sources.get("subscribed_instruments", [])),
            last_sync_at=last_sync_at,
            failure_count=failure_count,
            macro=_macro_settings(record),
            equity=_equity_settings(record),
            news=_news_settings(record),
        ),
        notifications=_notification_settings(record),
        secrets=SecretSettings(
            okx_api_key_masked=record.api_key_masked,
            okx_configured=record.api_configured,
            okx_permission="unknown" if record.api_configured else None,
        ),
        updated_at=record.updated_at,
    )
