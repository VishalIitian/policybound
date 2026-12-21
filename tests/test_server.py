from fastapi.testclient import TestClient

from policybound.providers import FakeLLM, call, say
from policybound.server import create_app

from .conftest import item_id


def scripted(*answers):
    queue = list(answers)
    return lambda: FakeLLM(script=queue)


def test_chat_and_approval_flow(store):
    laptop = item_id(store, "ORD-20112", "EL-LP01")
    app = create_app(store, llm_factory=scripted(
        call("verify_customer", email="aditya.joshi@example.com", order_id="ORD-20112"),
        call("create_return", order_id="ORD-20112", item_ids=[laptop], condition="unopened", reason="too heavy"),
        call("issue_refund", order_id="ORD-20112", item_ids=[laptop], reason="return"),
        say("Your return is accepted. The refund of ₹54,999 is pending approval by our staff."),
    ), admin_key="")
    client = TestClient(app)
    r = client.post("/api/chat", json={"message": "Return my unopened laptop. aditya.joshi@example.com ORD-20112"})
    assert r.status_code == 200
    body = r.json()
    assert body["verified_as"] == "Aditya Joshi"
    assert [e["name"] for e in body["events"]] == ["verify_customer", "create_return", "issue_refund"]
    pending = client.get("/api/admin/approvals").json()
    assert len(pending) == 1 and pending[0]["amount"] == 54999
    decided = client.post(f"/api/admin/approvals/{pending[0]['id']}", json={"decision": "approve", "note": "ok"})
    assert decided.json()["status"] == "issued"
    assert client.get("/api/admin/approvals").json() == []
    assert client.post(f"/api/admin/approvals/{pending[0]['id']}", json={"decision": "approve"}).status_code == 409
    convo = client.get(f"/api/admin/conversations/{body['conversation_id']}").json()
    assert convo["customer"] == {"name": "Aditya Joshi", "email": "a***@example.com"}
    audit = client.get("/api/admin/audit").json()
    assert audit[0]["action"] == "approve_refund"


def test_conversation_continues(store):
    app = create_app(store, llm_factory=scripted(say("Hello! How can I help?"), say("Sure.")), admin_key="")
    client = TestClient(app)
    first = client.post("/api/chat", json={"message": "hi"}).json()
    second = client.post("/api/chat", json={"message": "ok", "conversation_id": first["conversation_id"]}).json()
    assert second["conversation_id"] == first["conversation_id"]
    assert second["conversation_usage"]["calls"] == 2


def test_staff_api_needs_the_key(store):
    client = TestClient(create_app(store, llm_factory=scripted(), admin_key="s3cret"))
    assert client.get("/api/admin/approvals").status_code == 401
    assert client.get("/api/admin/approvals", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/admin/approvals", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_pages_and_demo_accounts(store):
    client = TestClient(create_app(store, llm_factory=scripted(), admin_key=""))
    assert "/api/business" in client.get("/").text
    assert "Refunds waiting for approval" in client.get("/admin").text
    accounts = client.get("/api/demo-accounts").json()
    assert all(store.order(a["order_id"]) for a in accounts)
    assert all(store.customer_by_email(a["contact"]) for a in accounts)
    assert "₹5,000" in client.get("/api/policy").json()["markdown"]
    info = client.get("/api/business").json()
    assert (info["name"], info["verify_with"], info["order_prefix"]) == ("Kitebird", "email", "ORD-")


def test_the_server_serves_the_stores_business(glow):
    client = TestClient(create_app(glow, llm_factory=scripted(), admin_key=""))
    info = client.get("/api/business").json()
    assert (info["name"], info["verify_with"], info["order_prefix"]) == ("Glowleaf", "phone", "GL-")
    assert "Cash on delivery" in info["help_pages"]
    assert all(glow.customer_by_phone(a["contact"]) for a in client.get("/api/demo-accounts").json())
    assert "₹2,000" in client.get("/api/policy").json()["markdown"]


def test_message_limits(store):
    client = TestClient(create_app(store, llm_factory=scripted(), admin_key=""))
    assert client.post("/api/chat", json={"message": ""}).status_code == 422
    assert client.post("/api/chat", json={"message": "x" * 2001}).status_code == 422
    assert client.post("/api/chat", json={"message": "hi", "mode": "yolo"}).status_code == 422
