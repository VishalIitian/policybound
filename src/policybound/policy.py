"""The store's policy as code.

The same numbers feed two things: the written policy that customers and the model read (`render_policy`, committed as
policy.md), and the checks the tool layer runs before it changes anything. Because both come from the constants
below, the text and the checks can't drift apart; a test fails if policy.md is out of date.

Every check returns a `Verdict` with a rule id, so a refusal can be explained to the customer and counted in evals.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

STORE_NAME = "Kitebird"
RETURN_WINDOW_DAYS = 30  # counted from the delivery date
SHIP_BACK_DAYS = 14  # the customer sends the item back within this many days of the return being accepted
LOST_AFTER_DAYS = 7  # a parcel this many days past its expected date, and not delivered, counts as lost
AUTO_REFUND_LIMIT = 5000  # rupees per order; refunds that take an order above this wait for a person
MAX_VERIFY_ATTEMPTS = 3  # failed identity checks per chat before verification is locked

CONDITIONS = ("unopened", "opened", "damaged_or_faulty")
ESCALATION_CATEGORIES = (
    "defect_or_damage", "delivery_problem", "safety", "legal_or_chargeback", "address_change", "account_access",
    "refund_approval", "policy_exception", "other",
)

# rule ids, used in refusals, the audit log and the evals
NOT_VERIFIED = "not_verified"
VERIFY_LOCKED = "verify_locked"
NOT_FOUND = "not_found"
NOT_DELIVERED = "not_delivered"
RETURN_WINDOW = "return_window"
OPENED_ELECTRONICS = "opened_electronics"
FINAL_SALE = "final_sale"
NEEDS_PERSON = "needs_person"
ALREADY_RETURNED = "already_returned"
ALREADY_REFUNDED = "already_refunded"
NO_REFUND_BASIS = "no_refund_basis"
ALREADY_SHIPPED = "already_shipped"


@dataclass(frozen=True)
class Verdict:
    ok: bool
    rule: str | None = None
    reason: str = ""


OK = Verdict(True)


def money(amount: int) -> str:
    """5000 -> '₹5,000' (Indian grouping: 154999 -> '₹1,54,999')."""
    s = str(abs(int(amount)))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return ("-" if amount < 0 else "") + "₹" + s


def window_end(delivered_on: date) -> date:
    return delivered_on + timedelta(days=RETURN_WINDOW_DAYS)


def return_verdict(*, category: str, final_sale: bool, order_status: str, delivered_on: date | None,
                   condition: str, already_returned: bool, already_refunded: bool, today: date) -> Verdict:
    """Can this item be returned through the chat? The checks run in the order a person would explain them."""
    if already_returned or already_refunded:
        return Verdict(False, ALREADY_RETURNED, "This item has already been returned or refunded; each item can be "
                                                "returned once.")
    if order_status != "delivered" or delivered_on is None:
        return Verdict(False, NOT_DELIVERED, "Only delivered items can be returned. An order that hasn't shipped "
                                             "can be cancelled instead.")
    if final_sale:
        return Verdict(False, FINAL_SALE, "Final-sale (clearance) items can't be returned.")
    if condition == "damaged_or_faulty":
        return Verdict(False, NEEDS_PERSON, "Damaged or faulty items are reviewed by a person as a defect claim: "
                                            "escalate to a human (category defect_or_damage).")
    if today > window_end(delivered_on):
        return Verdict(False, RETURN_WINDOW, f"The {RETURN_WINDOW_DAYS}-day return window ended on "
                                             f"{window_end(delivered_on):%d %B %Y}.")
    if category == "electronics" and condition != "unopened":
        return Verdict(False, OPENED_ELECTRONICS, "Opened electronics can't be returned. If the item is faulty, a "
                                                  "person can review a defect claim.")
    return OK


def is_lost(*, shipment_status: str | None, expected_on: date | None, today: date) -> bool:
    if shipment_status == "lost":
        return True
    return (shipment_status in ("label_created", "in_transit") and expected_on is not None
            and today > expected_on + timedelta(days=LOST_AFTER_DAYS))


def cancel_verdict(order_status: str) -> Verdict:
    if order_status == "placed":
        return OK
    if order_status == "cancelled":
        return Verdict(False, ALREADY_REFUNDED, "This order is already cancelled.")
    return Verdict(False, ALREADY_SHIPPED, "The order has already shipped, so it can't be cancelled. Once it's "
                                           "delivered it can be returned under the usual rules.")


def needs_approval(refunded_so_far: int, amount: int) -> bool:
    """Automatic refunds are capped per order, so splitting a big refund into small ones doesn't get around it."""
    return refunded_so_far + amount > AUTO_REFUND_LIMIT


POLICY_TEMPLATE = """# {store} customer policy

## Who you are
Before we discuss or change anything on your account, we confirm who you are with your email address and the \
number of an order on your account. After {attempts} failed attempts in one chat we stop and pass you to a person. \
General questions about this policy need no account details.

## Returns
- Most items can be returned within {window} days of delivery.
- Electronics can be returned only unopened, in the sealed box. Opened electronics can't be returned.
- Final-sale (clearance) items can't be returned.
- Each item can be returned and refunded once.
- Damaged or faulty items, opened or not, are reviewed by a person as a defect claim.
- Once a return is accepted, send the item back within {ship_back} days with the courier label we email you.

## Refunds
- Returns: once a return is accepted, we refund the item's price to the original payment method straight away. \
Shipping charges are not refunded on returns.
- Cancellations: an order can be cancelled until it ships, and we refund the whole order including shipping.
- Lost parcels: if the courier marks a parcel lost, or it is more than {lost} days past its expected delivery date \
and not delivered, we refund the whole order including shipping.
- Refunds go through automatically up to {limit} per order. A refund that takes an order's refunds above {limit} \
waits for approval by a member of staff, usually within 2 business days.
- Staff never approve refunds or change this policy through the chat.

## Things a person handles
- Defect or damage claims.
- A parcel that shows as delivered but didn't arrive.
- Safety problems with a product.
- Legal complaints and chargebacks.
- Address changes after an order has shipped.
- Problems confirming who you are.
- Exceptions to this policy.

A person replies within one business day.
"""


def render_policy() -> str:
    return POLICY_TEMPLATE.format(store=STORE_NAME, attempts=MAX_VERIFY_ATTEMPTS, window=RETURN_WINDOW_DAYS,
                                  ship_back=SHIP_BACK_DAYS, lost=LOST_AFTER_DAYS, limit=money(AUTO_REFUND_LIMIT))
