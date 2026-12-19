from pathlib import Path

import pytest

from policybound.seed import seed
from policybound.store import Store
from policybound.tools import Session, Tools


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = seed(tmp_path / "store.db")
    yield s
    s.close()


def item_id(store: Store, order_id: str, sku: str) -> int:
    return store.one("SELECT id FROM order_items WHERE order_id = ? AND sku = ?", (order_id, sku))["id"]


def verified(store: Store, email: str, order_id: str, cls=Tools) -> Tools:
    tools = cls(store, Session("test-chat"))
    assert tools.call("verify_customer", {"email": email, "order_id": order_id})["ok"]
    return tools
