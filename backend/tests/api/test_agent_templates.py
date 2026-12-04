"""提示词模板接口：变量白名单、预览渲染、hash 与「不调模型、不落库」自证。

数据全部走业务写入路径落库（标的同步 + K 线 upsert），不手写响应形状；对「没写库」的
断言同时看响应字段与 `settings` 表的实际行数——只信响应里的自报数字不算取证。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agent import CONTRACT_TEXT, DEFAULT_TEMPLATE, OpenAiCompatibleProvider
from app.core import Bar, Timeframe
from app.db import session_scope
from app.instrument import sync_instruments
from app.market import upsert_candles
from app.settings import SettingsRow
from tests.factories.instruments import make_ref

INST_ID = "XAAPL-USDT"
AS_OF = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
DAY = timedelta(days=1)
BARS = 30
#: 未来那根的独占哨兵：出现在渲染文本里就说明前视隔离在接口路径上失效。
SENTINEL = Decimal("999999")


def _seed_bars(*, future: bool = False) -> None:
    """登记标的并写入 30 根已完结日线；可选再写一根「未来」的哨兵根。"""

    sync_instruments([make_ref()])
    rows = [
        Bar(
            inst_id=INST_ID,
            timeframe=Timeframe.parse("1d"),
            open_time=AS_OF - DAY * (BARS - 1 - index),
            open=Decimal(100 + index),
            high=Decimal(101 + index),
            low=Decimal(99 + index),
            close=Decimal(100 + index),
            volume=Decimal(10 + index),
            confirm=True,
            source="okx_spot",
        )
        for index in range(BARS)
    ]
    if future:
        rows.append(
            Bar(
                inst_id=INST_ID,
                timeframe=Timeframe.parse("1d"),
                open_time=AS_OF + DAY,
                open=SENTINEL,
                high=SENTINEL,
                low=SENTINEL,
                close=SENTINEL,
                volume=Decimal(1),
                confirm=True,
                source="okx_spot",
            )
        )
    upsert_candles(rows)


def _preview(client: TestClient, *, template_id: str = "t1") -> dict:
    response = client.post(
        "/api/agent-templates/preview",
        json={
            "template_id": template_id,
            "inst_id": INST_ID,
            "bar": "1d",
            "as_of": "2026-11-30T16:00:00Z",
            "position": {"side": "flat", "qty": "0"},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _save(client: TestClient, **overrides: object) -> dict:
    body: dict[str, object] = {
        "id": "t1",
        "name": "默认",
        "system": "你是量化交易助手。",
        "user": "标的 {{inst_id}}，周期 {{bar}}。\n{{contract}}",
        "bars_count": 20,
    }
    body.update(overrides)
    response = client.put("/api/agent-templates", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _settings_rows() -> int:
    with session_scope() as session:
        return session.scalar(select(func.count()).select_from(SettingsRow)) or 0


def test_template_list_returns_builtin_default(client: TestClient) -> None:
    """一条都没配时列表不为空：内置默认模板就是可用模板。"""

    response = client.get("/api/agent-templates")

    assert response.status_code == 200
    templates = response.json()["templates"]
    assert [item["id"] for item in templates] == [DEFAULT_TEMPLATE.id]
    assert templates[0]["version"] == DEFAULT_TEMPLATE.version


def test_saving_template_with_undefined_variable_returns_400_with_name(
    client: TestClient,
) -> None:
    """AC6：写了 `{{不存在的变量}}` 保存时返回 400，并指出变量名。"""

    response = client.put(
        "/api/agent-templates",
        json={
            "id": "t2",
            "name": "坏模板",
            "system": "",
            "user": "标的 {{inst_id}}，{{不存在的变量}}",
            "bars_count": 20,
        },
    )

    assert response.status_code == 400, response.text
    assert "不存在的变量" in response.json()["detail"]


def test_saved_template_bumps_version_only_when_content_changes(client: TestClient) -> None:
    """模板要版本化：内容变了 +1，原样再存一次保持原版本。"""

    first = _save(client)
    same = _save(client)
    changed = _save(client, user="标的 {{inst_id}}，周期 {{bar}}，请谨慎。\n{{contract}}")

    assert first["version"] == 2  # 默认模板是 1，第一次保存即升到 2
    assert same["version"] == first["version"]
    assert changed["version"] == first["version"] + 1


def test_preview_returns_text_variables_and_hash(client: TestClient) -> None:
    """AC9：预览返回最终文本、每个变量的值、hash，且没有发起模型调用、没有写库。"""

    _seed_bars()
    assert _settings_rows() == 0

    called: list[object] = []

    def _fail_if_called(*args: object, **kwargs: object) -> str:
        called.append((args, kwargs))
        raise AssertionError("预览路径不允许调用模型")

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(OpenAiCompatibleProvider, "chat", _fail_if_called)
        body = _preview(client)

    assert called == []
    assert body["template_id"] == DEFAULT_TEMPLATE.id
    assert body["inst_id"] == INST_ID
    assert body["bar"] == "1d"
    assert body["as_of"] == "2026-11-30T16:00:00Z"
    assert body["model_calls"] == 0
    assert body["db_writes"] == 0
    assert body["prompt_hash"] and len(body["prompt_hash"]) == 64
    assert body["variables"]["inst_id"] == INST_ID
    assert body["variables"]["bar"] == "1d"
    assert set(body["variables_used"]) <= set(body["variables"])
    assert INST_ID in body["user"]
    assert body["fetch_ms"] >= 0
    assert body["render_ms"] >= 0
    # 自证之外再看一眼真实的表：预览没有顺手写入默认设置行。
    assert _settings_rows() == 0


def test_preview_bars_table_uses_configured_count_and_excludes_future(
    client: TestClient,
) -> None:
    """AC8：`bars_count=20` 时恰好 20 行，最新一行是 `as_of` 那根，未来根进不来。"""

    _seed_bars(future=True)
    _save(client, bars_count=20)

    body = _preview(client)
    rows = body["variables"]["bars_table"].splitlines()

    assert body["variables"]["bars_count"] == "20"
    assert len(rows) == 20
    assert rows[-1].startswith("2026-11-30 16:00")
    assert rows[0].startswith("2026-11-11 16:00")
    assert "999999" not in body["user"]
    assert body["variables"]["last_close"] == "129"


def test_preview_appends_contract_when_template_omits_it(client: TestClient) -> None:
    """AC7：模板里漏写 `{{contract}}`，渲染后末尾被自动追加。"""

    _seed_bars()
    _save(client, user="标的 {{inst_id}}，周期 {{bar}}。")

    body = _preview(client)

    assert body["user"].startswith(f"标的 {INST_ID}，周期 1d。")
    assert body["user"].endswith(CONTRACT_TEXT.splitlines()[-1])
    assert "输出契约" in body["user"]
    assert "contract" in body["variables_used"]


def test_editing_the_template_changes_the_prompt_hash(client: TestClient) -> None:
    """AC10：同一模板同一数据两次渲染 hash 相同；改模板后 hash 变化。"""

    _seed_bars()
    first = _preview(client)["prompt_hash"]
    second = _preview(client)["prompt_hash"]
    assert first == second

    _save(client, user="标的 {{inst_id}}，周期 {{bar}}，请更保守一些。\n{{contract}}")
    edited = _preview(client)

    assert edited["template_version"] == 2
    assert edited["prompt_hash"] != first


def test_preview_of_unknown_template_returns_404(client: TestClient) -> None:
    _seed_bars()

    response = client.post(
        "/api/agent-templates/preview",
        json={
            "template_id": "missing",
            "inst_id": INST_ID,
            "bar": "1d",
            "as_of": "2026-11-30T16:00:00Z",
        },
    )

    assert response.status_code == 404
    assert "missing" in response.json()["detail"]


def test_preview_of_unknown_instrument_returns_404(client: TestClient) -> None:
    """标的没登记时说清是哪个标的，不返回半截渲染结果。"""

    response = client.post(
        "/api/agent-templates/preview",
        json={
            "template_id": "t1",
            "inst_id": "NOPE-USDT",
            "bar": "1d",
            "as_of": "2026-11-30T16:00:00Z",
        },
    )

    assert response.status_code == 404
    assert "NOPE-USDT" in response.json()["detail"]


def test_preview_rejects_bars_count_outside_the_range(client: TestClient) -> None:
    """根数区间是契约的一部分：越界值由请求模型直接 422，不等到渲染。"""

    response = client.put(
        "/api/agent-templates",
        json={"id": "t1", "user": "标的 {{inst_id}}", "bars_count": 5},
    )

    assert response.status_code == 422
