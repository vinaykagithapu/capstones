import pytest

from app.tools import ToolError, Tools


@pytest.fixture()
def tools(config):
    return Tools(config.data_dir / "orders.json", max_refund_cents=20_000)


def test_lookup_known_order(tools):
    order = tools.lookup_order("A-1001")
    assert order["status"] == "shipped"
    assert order["carrier"] == "BlueDart"


def test_lookup_is_case_insensitive(tools):
    assert tools.lookup_order("a-1001")["id"] == "A-1001"


def test_lookup_unknown_order_raises(tools):
    with pytest.raises(ToolError) as exc:
        tools.lookup_order("Z-9999")
    assert exc.value.code == "order_not_found"


def test_refund_within_cap(tools):
    result = tools.draft_refund("A-1002", 4_500, "does not fit")
    assert result["status"] == "draft"
    assert result["amount_cents"] == 4_500


def test_refund_above_agent_limit_raises(tools):
    with pytest.raises(ToolError) as exc:
        tools.draft_refund("A-1002", 45_000, "test")
    assert exc.value.code == "over_agent_limit"


def test_refund_above_refundable_balance_raises(tools):
    with pytest.raises(ToolError) as exc:
        tools.draft_refund("A-1004", 1_000, "final sale")
    assert exc.value.code == "amount_exceeds_order"


def test_run_rejects_unknown_tool(tools):
    call = tools.run("delete_everything")
    assert call.ok is False
    assert "tool_not_allowed" in call.error


def test_run_records_every_call(tools):
    tools.run("lookup_order", order_id="A-1001")
    assert [call.name for call in tools.calls] == ["lookup_order"]
