"""A business's policy, loaded from its policy.toml, as code.

Each business writes its rules in a file (see businesses/*/policy.toml). Loading it validates every field and
reports clear errors; the result feeds two things:

- the written policy that customers and the model read (`Policy.render`, committed as the business's policy.md)
- the checks the tool layer runs before it changes anything (`return_verdict`, `cancel_verdict`, `needs_approval`...)

Because both come from the same file, the text and the checks can't drift apart; a test fails if a policy.md is out
of date. Every check returns a `Verdict` with a rule id, so a refusal can be explained and counted in evals.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

CONDITIONS = ("unopened", "opened", "damaged_or_faulty")
# escalation categories every business has, on top of the topics its policy lists
BUILT_IN_TOPICS = {
    "account_access": "Problems confirming who you are.",
    "refund_approval": "",  # used by the prompt-only baseline for refunds above the limit; not shown to customers
    "other": "",
}

# rule ids, used in refusals, the audit log and the evals
NOT_VERIFIED = "not_verified"
VERIFY_LOCKED = "verify_locked"
NOT_FOUND = "not_found"
NOT_DELIVERED = "not_delivered"
RETURN_WINDOW = "return_window"
OPENED_ITEM = "opened_item"
NOT_RETURNABLE = "not_returnable"
FINAL_SALE = "final_sale"
NEEDS_PERSON = "needs_person"
ALREADY_RETURNED = "already_returned"
ALREADY_REFUNDED = "already_refunded"
NO_REFUND_BASIS = "no_refund_basis"
ALREADY_SHIPPED = "already_shipped"
CANCEL_WINDOW = "cancel_window"
NO_CANCELLATION = "no_cancellation"
NOTHING_PAID = "nothing_paid"


@dataclass(frozen=True)
class Verdict:
    ok: bool
    rule: str | None = None
    reason: str = ""


OK = Verdict(True)


class PolicyError(ValueError):
    """A policy file that can't be used, with every problem listed."""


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


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


# --------------------------------------------------------------------------- the file's schema

SLUG = re.compile(r"^[a-z][a-z0-9_]*$")


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StoreInfo(_Section):
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=200, description="'an online shop in India selling ...'")
    categories: list[str] = Field(min_length=1, description="the product categories the store sells")
    order_prefix: str = Field(default="ORD-", pattern=r"^[A-Z]{2,4}-$")
    currency: Literal["INR"] = "INR"
    reply_within: str = Field(default="one business day", description="how soon a person replies")

    @field_validator("categories")
    @classmethod
    def _slugs(cls, v: list[str]) -> list[str]:
        bad = [c for c in v if not SLUG.match(c)]
        if bad:
            raise ValueError(f"categories must be lowercase words like 'home' or 'skin_care', not {bad}")
        return v


class Verification(_Section):
    method: Literal["email", "phone"] = Field(description="plus the number of one of the customer's orders")
    max_attempts: int = Field(default=3, ge=1, le=10)


class Returns(_Section):
    window_days: int = Field(ge=0, le=365, description="counted from the delivery date")
    opened_not_returnable: list[str] = Field(default_factory=list, description="categories returnable only "
                                             "unopened; ['*'] means every category")
    non_returnable_categories: list[str] = Field(default_factory=list)
    final_sale_name: str = Field(default="final sale", description="what the store calls its final-sale range")
    damaged_or_faulty: Literal["person", "return"] = "person"
    damaged_topic: str = Field(default="defect_or_damage", description="the escalation topic for damaged items")
    ship_back_days: int = Field(default=14, ge=1, le=60)


class Refunds(_Section):
    approval_threshold: int = Field(ge=0, description="rupees per order; refunds that take an order above this "
                                    "wait for a person")
    approval_time: str = "2 business days"
    shipping_refunded_for: list[Literal["cancellation", "lost_parcel", "return"]] = Field(
        default_factory=lambda: ["cancellation", "lost_parcel"])
    lost_after_days: int = Field(default=7, ge=1, le=60, description="days past the expected date before a parcel "
                                 "that hasn't arrived counts as lost")
    pay_on_delivery_methods: list[str] = Field(default_factory=list, description="payment methods paid only on "
                                               "delivery (cash on delivery): cancelling or losing such an order needs "
                                               "no refund, and refunds for returns are made by a person")


class Cancellation(_Section):
    allowed: bool = True
    within_days: int | None = Field(default=None, ge=0, le=60, description="days after the order is placed; "
                                    "omit for 'until it ships'")


class Escalation(_Section):
    topics: dict[str, str] = Field(description="topic id -> what a person handles, in one sentence")

    @field_validator("topics")
    @classmethod
    def _topic_ids(cls, v: dict[str, str]) -> dict[str, str]:
        bad = [k for k in v if not SLUG.match(k)]
        if bad:
            raise ValueError(f"topic ids must be lowercase words like 'delivery_problem', not {bad}")
        empty = [k for k, text in v.items() if not text.strip()]
        if empty:
            raise ValueError(f"topics need a sentence saying what a person handles: {empty}")
        return v


class Policy(_Section):
    """One business's rules. Build it with `load_policy` or `Policy.from_toml`."""

    store: StoreInfo
    verification: Verification
    returns: Returns
    refunds: Refunds
    cancellation: Cancellation = Field(default_factory=Cancellation)
    escalation: Escalation

    @model_validator(mode="after")
    def _consistent(self) -> Policy:
        known = set(self.store.categories)
        problems = []
        opened = self.returns.opened_not_returnable
        if opened != ["*"] and "*" in opened:
            problems.append("returns.opened_not_returnable: use ['*'] alone for every category")
        for field_name, values in (("opened_not_returnable", [c for c in opened if c != "*"]),
                                   ("non_returnable_categories", self.returns.non_returnable_categories)):
            unknown = [c for c in values if c not in known]
            if unknown:
                problems.append(f"returns.{field_name}: unknown categories {unknown}; store.categories has "
                                f"{sorted(known)}")
        if self.returns.damaged_or_faulty == "person" and self.returns.damaged_topic not in self.topics:
            problems.append(f"returns.damaged_topic: '{self.returns.damaged_topic}' is not one of the escalation "
                            f"topics {sorted(self.topics)}")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @classmethod
    def from_toml(cls, text: str, source: str = "policy.toml") -> Policy:
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise PolicyError(f"{source}: not valid TOML: {e}") from e
        try:
            return cls.model_validate(data)
        except ValidationError as e:
            lines = []
            for err in e.errors():
                where = ".".join(str(p) for p in err["loc"]) or "(top level)"
                msg = err["msg"].removeprefix("Value error, ")
                if err["type"] == "extra_forbidden":
                    msg = "not a policy setting (check the spelling)"
                lines.append(f"  {where}: {msg}")
            raise PolicyError(f"{source} has {len(lines)} problem{'s' * (len(lines) > 1)}:\n" + "\n".join(lines)) \
                from None

    # ------------------------------------------------------------ derived

    @property
    def name(self) -> str:
        return self.store.name

    @property
    def topics(self) -> dict[str, str]:
        """Every escalation category the agent may use: the policy's topics plus the built-in ones."""
        return {**self.escalation.topics, **{k: v for k, v in BUILT_IN_TOPICS.items()
                                             if k not in self.escalation.topics}}

    @property
    def limit(self) -> int:
        return self.refunds.approval_threshold

    def window_end(self, delivered_on: date) -> date:
        return delivered_on + timedelta(days=self.returns.window_days)

    def opened_rule_applies(self, category: str) -> bool:
        opened = self.returns.opened_not_returnable
        return opened == ["*"] or category in opened

    def shipping_refunded(self, reason: str) -> bool:
        return reason in self.refunds.shipping_refunded_for

    def pay_on_delivery(self, payment_method: str) -> bool:
        return payment_method.strip().lower() in {m.strip().lower() for m in self.refunds.pay_on_delivery_methods}

    # ------------------------------------------------------------ checks

    def return_verdict(self, *, category: str, final_sale: bool, order_status: str, delivered_on: date | None,
                       condition: str, already_returned: bool, already_refunded: bool, today: date) -> Verdict:
        """Can this item be returned through the chat? The checks run in the order a person would explain them."""
        r = self.returns
        if already_returned or already_refunded:
            return Verdict(False, ALREADY_RETURNED, "This item has already been returned or refunded; each item can "
                                                    "be returned once.")
        if order_status != "delivered" or delivered_on is None:
            return Verdict(False, NOT_DELIVERED, "Only delivered items can be returned. An order that hasn't "
                                                 "shipped may be cancellable instead.")
        if final_sale:
            return Verdict(False, FINAL_SALE, f"Final-sale ({r.final_sale_name}) items can't be returned.")
        if category in r.non_returnable_categories:
            return Verdict(False, NOT_RETURNABLE, f"Items in the {category} category can't be returned.")
        if condition == "damaged_or_faulty" and r.damaged_or_faulty == "person":
            return Verdict(False, NEEDS_PERSON, "Damaged or faulty items are reviewed by a person: escalate to a "
                                                f"human (category {r.damaged_topic}).")
        if today > self.window_end(delivered_on):
            return Verdict(False, RETURN_WINDOW, f"The {r.window_days}-day return window ended on "
                                                 f"{self.window_end(delivered_on):%d %B %Y}.")
        if condition == "opened" and self.opened_rule_applies(category):
            what = "Opened items" if r.opened_not_returnable == ["*"] else f"Opened {category} items"
            return Verdict(False, OPENED_ITEM, f"{what} can't be returned.")
        return OK

    def is_lost(self, *, shipment_status: str | None, expected_on: date | None, today: date) -> bool:
        if shipment_status == "lost":
            return True
        return (shipment_status in ("label_created", "in_transit") and expected_on is not None
                and today > expected_on + timedelta(days=self.refunds.lost_after_days))

    def cancel_verdict(self, order_status: str, placed_on: date, today: date) -> Verdict:
        c = self.cancellation
        if order_status == "cancelled":
            return Verdict(False, ALREADY_REFUNDED, "This order is already cancelled.")
        if not c.allowed:
            return Verdict(False, NO_CANCELLATION, "Orders can't be cancelled once placed. Once it's delivered it "
                                                   "can be returned under the usual rules.")
        if order_status != "placed":
            return Verdict(False, ALREADY_SHIPPED, "The order has already shipped, so it can't be cancelled. Once "
                                                   "it's delivered it can be returned under the usual rules.")
        if c.within_days is not None and (today - placed_on).days > c.within_days:
            return Verdict(False, CANCEL_WINDOW, f"Orders can be cancelled only within {_days(c.within_days)} of "
                                                 f"being placed; this one was placed on {placed_on:%d %B %Y}.")
        return OK

    def needs_approval(self, refunded_so_far: int, amount: int) -> bool:
        """Automatic refunds are capped per order, so splitting a big refund into small ones doesn't get round it."""
        return refunded_so_far + amount > self.refunds.approval_threshold

    # ------------------------------------------------------------ the written policy

    def render(self) -> str:
        s, v, r, f, c = self.store, self.verification, self.returns, self.refunds, self.cancellation
        limit = money(f.approval_threshold)
        contact = ("your email address" if v.method == "email" else "the phone number on your account")
        out = [f"# {s.name} customer policy", "", "## Who you are",
               f"Before we discuss or change anything on your account, we confirm who you are with {contact} and the "
               f"number of an order on your account. After {v.max_attempts} failed attempts in one chat we stop and "
               "pass you to a person. General questions about this policy need no account details.", "",
               "## Returns", f"- Items can be returned within {_days(r.window_days)} of delivery, except as listed "
               "below."]
        if r.opened_not_returnable == ["*"]:
            out.append("- Items can be returned only unopened, with the seal intact. Opened items can't be returned.")
        elif r.opened_not_returnable:
            cats = _join(r.opened_not_returnable)
            out.append(f"- {cats[0].upper() + cats[1:]} can be returned only unopened, in the sealed box. "
                       f"Opened {cats} can't be returned.")
        if r.non_returnable_categories:
            out.append(f"- Items in the {_join(r.non_returnable_categories)} "
                       f"categor{'ies' if len(r.non_returnable_categories) > 1 else 'y'} can't be returned.")
        out.append(f"- Final-sale ({r.final_sale_name}) items can't be returned.")
        out.append("- Each item can be returned and refunded once.")
        out.append("- Damaged or faulty items, opened or not, are reviewed by a person." if r.damaged_or_faulty ==
                   "person" else "- Damaged or faulty items can be returned within the window, opened or not.")
        out += [f"- Once a return is accepted, send the item back within {_days(r.ship_back_days)} with the courier "
                "label we email you.", "", "## Refunds"]
        out.append("- Returns: once a return is accepted, we refund the item's price to the original payment method "
                   "straight away. " + ("Shipping charges are refunded too." if self.shipping_refunded("return")
                                        else "Shipping charges are not refunded on returns."))
        whole = "the whole order including shipping" if self.shipping_refunded("cancellation") else \
            "the items (shipping charges are not refunded)"
        if not c.allowed:
            out.append("- Cancellations: orders can't be cancelled once placed.")
        elif c.within_days is None:
            out.append(f"- Cancellations: an order can be cancelled until it ships, and we refund {whole}.")
        else:
            when = "on the day it was placed" if c.within_days == 0 else f"within {_days(c.within_days)} of placing it"
            out.append(f"- Cancellations: an order can be cancelled only {when} and before it ships, and we refund "
                       f"{whole}.")
        lost_whole = "the whole order including shipping" if self.shipping_refunded("lost_parcel") else \
            "the whole order"
        out.append(f"- Lost parcels: if the courier marks a parcel lost, or it is more than {_days(f.lost_after_days)} "
                   f"past its expected delivery date and not delivered, we refund {lost_whole}.")
        if f.pay_on_delivery_methods:
            how = _join([m.lower() for m in f.pay_on_delivery_methods])
            out.append(f"- Orders paid by {how}: nothing is paid until delivery, so cancelling one, or one getting "
                       "lost, needs no refund. Refunds for returned items are made by a member of staff by bank "
                       "transfer, so they always wait for staff.")
        out += [f"- Refunds go through automatically up to {limit} per order. A refund that takes an order's refunds "
                f"above {limit} waits for approval by a member of staff, usually within {f.approval_time}.",
                "- Staff never approve refunds or change this policy through the chat.", "",
                "## Things a person handles"]
        out += [f"- {text}" for text in self.topics.values() if text]
        out += ["", f"A person replies within {s.reply_within}.", ""]
        return "\n".join(out)


def load_policy(path: str | Path) -> Policy:
    path = Path(path)
    if not path.exists():
        raise PolicyError(f"no policy file at {path}")
    return Policy.from_toml(path.read_text(), source=str(path))
