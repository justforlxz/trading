"""新闻采集域：searxng（`categories=news`）轮询、三层去重、失败可见。

跨包只允许 `from app.news import ...`，发布的都是装配层与测试真正用到的名字：

- `sync`：跑一轮采集并落库；调度器与手动入口共用；
- `news_status`：健康组件读的进程内快照（最近一轮、下次计划、连空几轮）；
- `resolve_config`：`settings.data_sources.news` 的解析结果，调度器启动时用它登记
  首次计划时刻；
- `runtime` / `reset_runtime`：进程内采集状态，测试在用例之间清空。

持久化模型只发布两个名字，供装配根在建表前把 `news_items` / `news_instruments` 拉进
元数据（与 `app/watchlist` 发布 `WatchlistItemRow` 同一做法）。去重、查询展开、上游
客户端与落库都是包内实现细节：读侧（详情页与 AI 分析）的读取形状由各自的 issue 决定，
本域只负责把数据采进来。

定时只在 `app/jobs/market_data.py` 既有的调度轮次里，本包内没有任何定时原语。
"""

from app.news.config import resolve_config
from app.news.model import NewsInstrumentRow, NewsItemRow
from app.news.service import NewsRoundResult, news_status, reset_runtime, runtime, sync
from app.news.store import NewsItem, recent_for_instrument

__all__ = [
    "NewsInstrumentRow",
    "NewsItem",
    "NewsItemRow",
    "NewsRoundResult",
    "news_status",
    "recent_for_instrument",
    "reset_runtime",
    "resolve_config",
    "runtime",
    "sync",
]
