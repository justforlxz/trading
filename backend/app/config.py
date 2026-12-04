"""进程配置：唯一来源是环境变量（仓库根的 `.env.example` 是清单，密钥不入库）。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 后端包所在目录：`.env` 与 `alembic.ini` 按包路径定位，不依赖进程 cwd。
BACKEND_DIR = Path(__file__).resolve().parents[1]

#: OKX 私有 WebSocket 地址：模拟盘与实盘不是同一个域名。上游已公告 `8443` 将退役
#: （推送 `{"code":"64010","msg":"WebSocket port 8443 will be retired soon. Please
#: migrate to port 443."}`），因此默认走 `443`。
OKX_WS_PRIVATE_URL_DEMO = "wss://wspap.okx.com:443/ws/v5/private"
OKX_WS_PRIVATE_URL_PROD = "wss://ws.okx.com:443/ws/v5/private"


class Settings(BaseSettings):
    """运行期配置。

    字段名即环境变量名（大小写不敏感）。默认值只用于本地开发，
    CI 与生产环境由外部显式注入。
    """

    model_config = SettingsConfigDict(
        # 仓库根的 `.env`（AGENTS.md 的 `cp .env.example .env` 落点），与进程 cwd 无关：
        # 后端常以 backend/ 为 cwd 启动，写相对路径会让根 `.env` 被静默忽略。
        env_file=BACKEND_DIR.parent / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "dev"
    log_level: str = "INFO"
    # 测试模式：装配根跳过「启动即要花钱、测试装配自己会准备」的部分——库结构推进、
    # 每日权益快照线程、常驻推送集线器与事件管道。生产环境必须保持关闭（默认值）；
    # 需要这些后台服务的用例自行覆盖 `TEST_MODE` 后再建应用。
    test_mode: bool = False

    # PostgreSQL 连接串，必须由外部注入（`.env.example` 是清单）。
    # 没有内建默认值：本地地址属于「怎么起库」，由 `make db-up` 与测试各自决定。
    database_url: str
    # 表落在哪个 schema。留空走连接的默认 search_path（public）；测试用它换独立临时 schema。
    database_schema: str | None = None

    # 行情与私有接口共用同一个上游域名（模拟盘靠请求头区分，不是另一个域名）。
    okx_rest_base_url: str = "https://www.okx.com"
    okx_http_timeout_seconds: float = 10.0
    # 限流重试上限：命中上游限流后最多再试几次，用尽即报「限流」错误。
    okx_http_max_retries: int = 3
    # 令牌桶容量与补充速率：按上游最紧的公共行情配额（20 次 / 2 秒）折算。
    okx_rate_limit_capacity: int = 20
    okx_rate_limit_refill_per_second: float = 10.0

    # 宏观数据源的上游地址：与 OKX 一样只从配置读取，provider 实现里不写 URL。
    # 财政部 CSV 的 `{year}` 由 treasury provider 替换成当前年份。
    macro_treasury_url: str = (
        "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
        "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve"
        "&field_tdr_date_value={year}&page&_format=csv"
    )
    macro_cboe_url: str = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
    macro_yahoo_tnx_url: str = (
        "https://query1.finance.yahoo.com/v8/finance/chart/%5ETNX?interval=1m&range=1d"
    )
    macro_yahoo_vix_url: str = (
        "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?interval=1m&range=1d"
    )

    # 新闻数据源（自建 searxng）的地址。与宏观、美股同一约定：字面量 URL 只在
    # 本文件里，抓取实现从配置读。searxng 是自建实例，换域名时改环境变量即可。
    news_searxng_url: str = "https://searxng.mkacg.com"

    # 美股行情源的上游地址模板：`{symbol}` 由 provider 替换成标的名（`SPY`）。
    # 与宏观、OKX 同一约定——地址只从配置读，provider 实现里不写 URL。
    # 需要 API key 的供应商（Alpha Vantage / Finnhub / Polygon）同样只从这里读密钥，
    # 本单只实现无需 key 的 Yahoo 与 Stooq。
    equity_yahoo_url: str = (
        "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1m&range=1d"
    )
    # 同一实现的日线地址：`range=3mo` 给约 63 个交易日，够算 20 周期 ATR 并留出余量。
    # 分钟级与日线是两份上游摘要，模板必须分别写：一份模板给不出两个粒度。
    equity_yahoo_daily_url: str = (
        "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=3mo"
    )
    # Stooq 的代码是小写 + 市场后缀（`SPY` → `spy.us`），后缀写在这份模板里。
    equity_stooq_url: str = "https://stooq.com/q/d/l/?s={symbol}.us&i=d"

    # 按需 K 线同步在进程内的并发上限：单进程部署没有独立 worker，线程数即上限。
    on_demand_sync_max_concurrency: int = Field(default=2, ge=1)

    # 持仓卡片列表的尘埃阈值（USDT）：名义价值低于它的持仓不展示。账户里转换剩下的
    # 零头（`BTC 7.3e-9`）各占一张卡片，会把真正有意义的持仓挤掉；快照行照旧保留，
    # 过滤只发生在卡片列表与「已隐藏 N 条」的说明上。
    position_dust_notional: float = Field(default=1.0, ge=0)

    # 私有交易接口凭据。密钥只经环境变量注入，没有内建默认值，也不进仓库；
    # 未配置时私有客户端在构造阶段就报错，而不是发一次必然失败的请求。
    okx_api_key: str = ""
    okx_secret_key: str = ""
    okx_passphrase: str = ""
    # 请求头 `x-simulated-trading: 1`：模拟盘（demo trading）与实盘的唯一区别。
    # 默认打开模拟盘，实盘必须由外部显式改配置。
    okx_demo: bool = True
    # 私有 WebSocket 地址。留空按 `okx_demo` 推导：模拟盘 `wspap`、实盘 `ws`；
    # 只有上游迁移地址时才需要显式覆盖。
    okx_ws_private_url: str = ""
    # 技术类提醒用的 K 线周期：订阅这个周期的 K 线，只在这根确认收盘时产生事件。
    # 只开放 1h / 4h / 1d；上游频道名（candle1H 等）由交易所适配层转换。
    okx_candle_bar: Literal["1h", "4h", "1d"] = "1h"

    # 通知通道的敏感值与交易所密钥同一约定：只经环境变量注入，不落库、不回显。
    # 非敏感部分（Telegram chat_id、Webhook 接收地址）在设置文档的 notifications 分组里。
    telegram_bot_token: str = ""
    webhook_signing_secret: str = ""
    # Telegram 机器人接口地址。字面量 URL 只允许出现在本文件，通道从配置读。
    telegram_api_base: str = "https://api.telegram.org"

    # Agent 模型端点（OpenAI 兼容）。地址与模型允许在设置文档的 `agent` 分组里覆盖，
    # 这里只提供未覆盖时的取值；密钥**只**经环境变量注入，不落库、不回显、不进日志。
    # 三者默认都留空：`group/flash` 是外部配置给的值，不是代码里的默认值。
    agent_base_url: str = ""
    agent_model: str = ""
    agent_api_key: str = ""

    @property
    def ws_private_url(self) -> str:
        """私有 WebSocket 地址：显式覆盖优先，否则按模拟盘/实盘选择。"""

        override = self.okx_ws_private_url.strip()
        if override:
            return override
        return OKX_WS_PRIVATE_URL_DEMO if self.okx_demo else OKX_WS_PRIVATE_URL_PROD


@lru_cache
def get_settings() -> Settings:
    """按进程缓存配置，避免每次请求重复解析环境变量。"""

    return Settings()
