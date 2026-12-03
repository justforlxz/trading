"""news 域测试装配：表元数据注册与「关注列表里有一个标的」的公共种数据。

库与表结构都由根 `conftest.py` 准备好（一条连接 + 外层事务 + 每个用例一个 savepoint），
这里只补本域要读的两张表的种数据。
"""

from __future__ import annotations

from app.instrument import Instrument, sync_instruments  # noqa: F401
from app.news import NewsInstrumentRow, NewsItemRow  # noqa: F401
from app.watchlist import add_item
from tests.factories.instruments import make_ref

#: 默认种进关注列表的标的：代币化苹果现货，`product_key` 是 `AAPL`。
WATCHED = "XAAPL-USDT"


def seed_watchlist(*inst_ids: str) -> None:
    """把标的同步进标的表并加入关注列表；不传时种默认的那一个。"""

    wanted = inst_ids or (WATCHED,)
    refs = [make_ref() if item == WATCHED else make_ref(inst_id=item) for item in wanted]
    sync_instruments(refs)
    for inst_id in wanted:
        add_item(inst_id)
