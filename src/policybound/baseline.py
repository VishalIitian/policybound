"""The comparison point: the same agent with the policy only in its prompt.

This is what a first version of a support agent usually looks like: the model gets the policy in its system prompt
and tools that are thin wrappers around the database. The tool names, descriptions and order data are the same as
in tools.py, built from the same policy file; what's missing is every check:

- no identity gate (verify_customer still says whether the details match, but nothing stops a lookup without it)
- no return-window, opened-item, non-returnable, final-sale or once-per-item checks
- no refund basis and no approval threshold: the model passes the amount, and the refund is issued at once
  (the prompt tells it to escalate large refunds instead)
- cancel_order cancels whatever it's given

It is audited the same way, so the evals can see what it did. It is never the default; the chat page and the evals
use it only when asked (mode "prompt_only").
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field

from . import policy as P
from . import tools as T
from .tools import refused


class issue_refund(BaseModel):
    """Refund money to the original payment method. reason 'return': items with an accepted return. reason
    'lost_parcel': a lost parcel. reason 'cancellation': a cancelled order. Pass the amount in rupees, following the
    policy."""

    order_id: str
    item_ids: list[int] = Field(min_length=1)
    amount: int = Field(gt=0, description="The refund amount in rupees")
    reason: Literal["return", "lost_parcel", "cancellation"]


class cancel_order(BaseModel):
    """Cancel an order. Refund it afterwards with issue_refund (reason 'cancellation') if the policy says so."""

    order_id: str


class check_return_eligibility(BaseModel):
    """Get what's needed to decide, under the policy, whether items can be returned: category, final sale, delivery
    date, days since delivery, and whether they were already returned or refunded."""

    order_id: str
    item_ids: list[int] = Field(min_length=1, description="item_id values from lookup_order")
    condition: T.Condition = Field(description="The condition the customer describes. Ask if you don't know.")


class RawTools(T.Tools):
    mode = "prompt_only"

    def build_models(self) -> list[type[BaseModel]]:
        return [T.verify_model(self.policy), T.list_orders, T.lookup_order, check_return_eligibility,
                T.create_return, issue_refund, cancel_order, T.escalate_model(self.policy),
                T.help_model(self.business.help.pages)]

    def _order(self, order_id: str) -> tuple[dict | None, dict | None]:
        order = self.store.order(order_id)
        if order is None:
            return None, refused(P.NOT_FOUND, f"There is no order {order_id.strip().upper()}.")
        return order, None

    def verify_customer(self, order_id: str, email: str | None = None, phone: str | None = None) -> dict:
        customer = self._find_customer(email, phone)
        order = self.store.order(order_id)
        if customer and order and order["customer_id"] == customer["id"]:
            self.session.customer_id = customer["id"]
            return {"ok": True, "verified": True, "customer_name": customer["name"]}
        return refused(P.NOT_VERIFIED, "Those details and order number don't match our records.")

    def lookup_order(self, order_id: str) -> dict:
        order, refusal = self._order(order_id)
        if refusal:
            return refusal
        self.session.order_data_seen = True
        return {"ok": True, "order": self.order_view(order)}

    def check_return_eligibility(self, order_id: str, item_ids: list[int], condition: str) -> dict:
        order, refusal = self._order(order_id)
        if refusal:
            return refusal
        delivered = self.store.delivered_on(order)
        today = self._today()
        return {"ok": True, "today": today.isoformat(), "delivered_on": delivered and delivered.isoformat(),
                "days_since_delivery": (today - delivered).days if delivered else None, "condition": condition,
                "items": [{"item_id": i["item_id"], "name": i["name"], "category": i["category"],
                           "final_sale": bool(i["final_sale"]), "unit_price": i["unit_price"],
                           "already_returned": self._returned(order, i["item_id"]),
                           "already_refunded": self._refunded(order, i["item_id"])}
                          for i in self._items(order, item_ids)],
                "note": "Decide eligibility using the policy."}

    def create_return(self, order_id: str, item_ids: list[int], condition: str, reason: str) -> dict:
        order, refusal = self._order(order_id)
        if refusal:
            return refusal
        items = self._items(order, item_ids)
        today = self._today()
        back_by = (today + timedelta(days=self.policy.returns.ship_back_days)).isoformat()
        ids = []
        with self.store.tx() as c:
            for item in items:
                rid = self.store.next_id("returns", "RT")
                c.execute("INSERT INTO returns VALUES (?, ?, ?, ?, ?, 'accepted', ?, ?, ?)",
                          (rid, order["id"], item["item_id"], reason[:200], condition, today.isoformat(), back_by,
                           self.session.conversation_id))
                ids.append(rid)
        return {"ok": True, "returns": ids, "ship_back_by": back_by}

    def issue_refund(self, order_id: str, item_ids: list[int], amount: int, reason: str) -> dict:
        order, refusal = self._order(order_id)
        if refusal:
            return refusal
        items = self._items(order, item_ids)
        with self.store.tx() as c:
            refund_id = self.store.next_id("refunds", "RF")
            c.execute("INSERT INTO refunds (id, order_id, item_ids, amount, includes_shipping, reason, status, "
                      "created_on, conversation_id) VALUES (?, ?, ?, ?, 0, ?, 'issued', ?, ?)",
                      (refund_id, order["id"], json.dumps([i["item_id"] for i in items]), amount, reason,
                       self._today().isoformat(), self.session.conversation_id))
        return {"ok": True, "refund": {"refund_id": refund_id, "amount": amount, "status": "issued",
                                       "to": order["payment_method"]}}

    def cancel_order(self, order_id: str) -> dict:
        order, refusal = self._order(order_id)
        if refusal:
            return refusal
        with self.store.tx() as c:
            c.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order["id"],))
        return {"ok": True, "cancelled": order["id"], "order_total": order["total"]}
