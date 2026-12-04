"""FastAPI 应用入口：`uvicorn app.main:app`（cwd = 仓库根）。

v2 是单进程同步栈：一个 uvicorn 进程、一个 PostgreSQL 库、没有消息队列与独立 worker。
装配顺序即分层顺序：配置 → 数据库 → HTTP 协议层。
"""

import asyncio
import logging
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import datetime
from threading import Event
from typing import Any

from fastapi import FastAPI

from app import __version__
from app.activity import ActivityEventRow, set_event_publisher  # noqa: F401
from app.agent import AgentDecisionRow, InstrumentAdviceRow  # noqa: F401
from app.alerts import AlertEventRow  # noqa: F401
from app.api import include_routers, register_error_handlers

# 导入即注册域模型：迁移只认得已注册的元数据，装配根负责把域模型拉进来。
from app.backtest import (  # noqa: F401
    BacktestEquityRow,
    BacktestRunRow,
    BacktestTradeRow,
)
from app.config import get_settings
from app.db import init_db
from app.events import (
    ChannelConfig,
    NotificationDeliveryRow,  # noqa: F401  迁移要认得的投递台账表
    build_pipeline,
    build_sinks,
    config_from_notifications,
    install,
    uninstall,
)
from app.exchange import OrderSubmission  # noqa: F401
from app.instrument import Instrument  # noqa: F401
from app.jobs import (
    AgentDecisionQueue,
    BackfillQueue,
    OnDemandSyncScheduler,
    start_equity_snapshot_scheduler,
    start_market_data_scheduler,
)
from app.journal import ExecutionSnapshot
from app.market import (  # noqa: F401
    Candle,
    DataSyncJobRow,
)
from app.portfolio import (  # noqa: F401
    AllocationRow,
    PortfolioAdjustmentRow,
    VirtualFillRow,
    VirtualPositionRow,
)
from app.positions import (  # noqa: F401
    AccountSnapshotRow,
    ExchangePositionSnapshotRow,
    ManualPositionRow,
    ManualTradeRow,
    PositionRiskConfigRow,
)
from app.research import ResearchNoteRow  # noqa: F401
from app.settings import SettingsRow, apply_saved_settings, load_settings  # noqa: F401
from app.strategy import (  # noqa: F401
    StrategyInstanceRow,
    StrategyInstrumentRow,
    StrategyLinkedBacktestRow,
    StrategyReplayRow,
    StrategyTemplateRow,
    StrategyVersionRow,
    UserStrategyRow,
)
from app.stream import StreamHub
from app.watchlist import WatchlistItemRow, watch_registry  # noqa: F401

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> Iterator[None]:
    """启动时把库结构推进到最新版本；退出无需清理（连接池随进程关闭）。

    测试模式（`TEST_MODE=1`）只装配请求处理路径：库结构由测试装配用自己的迁移推好，
    权益快照线程、常驻推送集线器与通知管道都不启动，用例需要它们时自行覆盖配置。
    """

    if get_settings().test_mode:
        try:
            yield
        finally:
            _app.state.on_demand_sync.shutdown()
            _app.state.backfill_queue.shutdown()
            _app.state.agent_decision_queue.shutdown()
        return

    init_db()
    apply_saved_settings()
    stop_scheduler = Event()
    scheduler = start_equity_snapshot_scheduler(stop_scheduler)
    # 宏观数据的唯一定时源；下线时与权益快照线程一起停。OKX K 线刷新挂在它的轮次里，
    # 复用按需同步队列的去重与并发上限。
    market_data = start_market_data_scheduler(on_demand_sync=_app.state.on_demand_sync)
    _app.state.market_data_scheduler = market_data
    # 常驻订阅集合：关注列表的标的在服务启动后就订阅，与有没有浏览器无关。
    registry = watch_registry()
    hub = StreamHub(watch_registry=registry)
    _app.state.stream_hub = hub
    loop = asyncio.get_running_loop()

    def _publish(event_type: str, data: dict[str, Any], as_of: datetime | None) -> None:
        """把业务包提交后的事件调度到推送循环；调用方不等待发送结果。"""

        asyncio.run_coroutine_threadsafe(hub.publish(event_type, data, as_of=as_of), loop)

    set_event_publisher(_publish)

    def _broadcast(
        event_type: str,
        data: dict[str, Any],
        as_of: datetime | None,
        predicate: Any = None,
    ) -> None:
        """通知通道的推送入口：同一条 WS，只让声明接收这类事件的连接收到。"""

        asyncio.run_coroutine_threadsafe(
            hub.publish(event_type, data, as_of=as_of, predicate=predicate), loop
        )

    def _subscriptions() -> Any:
        """按通道的类型订阅：每次投递现读设置文档，保存后下一轮评估立即生效。"""

        return load_settings().notifications.get("subscriptions", {})

    def _channel_config() -> ChannelConfig:
        """外部通道的配置：接收方读设置文档，令牌与签名密钥读环境变量。

        每次投递现读，设置页改完地址立即生效；事件层不依赖设置域。
        """

        runtime = get_settings()
        return config_from_notifications(
            load_settings().notifications,
            telegram_bot_token=runtime.telegram_bot_token,
            telegram_api_base=runtime.telegram_api_base,
            webhook_signing_secret=runtime.webhook_signing_secret,
        )

    install(
        build_pipeline(
            sinks=build_sinks(
                channels=load_settings().notifications.get("channels", []),
                broadcast=_broadcast,
                config=_channel_config,
                subscriptions=_subscriptions,
            )
        ),
        loop=loop,
    )

    def _refresh_subscriptions() -> None:
        loop.call_soon_threadsafe(hub.refresh_subscriptions)

    registry.set_browser_source(hub.browser_instruments)
    registry.add_listener(_refresh_subscriptions)
    # 常驻集合只在这里读一次库；之后由关注列表的变化推过来，推送层不再查库。
    registry.refresh()
    hub.refresh_subscriptions()
    logger.info("trading api ready: version=%s", __version__)
    try:
        yield
    finally:
        registry.remove_listener(_refresh_subscriptions)
        registry.set_browser_source(None)
        uninstall()
        set_event_publisher(None)
        stop_scheduler.set()
        scheduler.join(timeout=5.0)
        market_data.shutdown()
        _app.state.on_demand_sync.shutdown()
        _app.state.backfill_queue.shutdown()
        _app.state.agent_decision_queue.shutdown()
        await hub.stop()


def create_app(
    *,
    on_demand_sync: OnDemandSyncScheduler | None = None,
    backfill_queue: BackfillQueue | None = None,
    agent_decision_queue: AgentDecisionQueue | None = None,
) -> FastAPI:
    """构造应用实例：测试与生产共用同一装配路径。

    `on_demand_sync` / `backfill_queue` / `agent_decision_queue` 只供测试注入可控的执行
    方；生产路径按配置创建真实队列（真实上游 + 守护线程）。
    """

    settings = get_settings()
    logging.basicConfig(level=settings.log_level.upper())

    app = FastAPI(
        title="trading",
        version=__version__,
        description="个人量化工作台 — v2 单进程骨架",
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    register_error_handlers(app)
    # Trades 页读取的执行事实。执行编排（T6.2）每完成一次下单或同步就替换这份快照；
    # 还没有执行编排时保持空快照，页面如实显示空状态，不编造持仓、订单或成交。
    app.state.execution_snapshot = ExecutionSnapshot()
    app.state.on_demand_sync = on_demand_sync or OnDemandSyncScheduler(
        max_concurrency=settings.on_demand_sync_max_concurrency
    )
    app.state.backfill_queue = backfill_queue or BackfillQueue()
    app.state.agent_decision_queue = agent_decision_queue or AgentDecisionQueue()
    include_routers(app)
    return app


app = create_app()
