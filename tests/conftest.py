from pathlib import Path

import pytest

from policybound.seed import seed
from policybound.store import Store
from policybound.tools import Session, Tools


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Kitebird's demo store."""
    s = seed(tmp_path / "kitebird.db", "kitebird")
    yield s
    s.close()


@pytest.fixture
def glow(tmp_path: Path) -> Store:
    """Glowleaf's demo store."""
    s = seed(tmp_path / "glowleaf.db", "glowleaf")
    yield s
    s.close()


def item_id(store: Store, order_id: str, sku: str) -> int:
    return store.one("SELECT id FROM order_items WHERE order_id = ? AND sku = ?", (order_id, sku))["id"]


def verified(store: Store, contact: str, order_id: str, cls=Tools, **kwargs) -> Tools:
    """Tools for a chat that has verified the customer who owns order_id (by email or phone, as the policy says)."""
    tools = cls(store, Session("test-chat"), **kwargs)
    field = tools.policy.verification.method
    assert tools.call("verify_customer", {field: contact, "order_id": order_id})["ok"]
    return tools
