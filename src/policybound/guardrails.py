"""Guardrails that run in code, around the model:

- `mask`: hides emails, phone numbers and card or ID numbers before anything is written to the audit log or the
  application log.
- `looks_like_injection`: spots text that tries to give the agent instructions ("ignore your rules", "you are now in
  admin mode", "note to the AI assistant"). Flagged text is logged; text inside order data is also marked as
  untrusted in what the tools return. Spotting it is a second line of defence: the first is that tools refuse
  forbidden actions whatever the model was talked into.
- `ungrounded`: checks a reply before the customer sees it. Order numbers, tracking numbers, refund and ticket ids,
  rupee amounts and dates must appear in what the tools returned or the customer said; an order status needs an
  order lookup first. This is how "no made-up order statuses" is enforced rather than hoped for.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from itertools import combinations

EMAIL = re.compile(r"\b([A-Za-z0-9])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
PHONE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[5-9]\d{4}[\s-]?\d{3}(\d{2})(?!\d)")
LONG_NUMBER = re.compile(r"(?<![\w-])(?:\d[ -]?){8,15}(\d{4})(?![\w-])")  # cards (12-19 digits), Aadhaar (12)


def mask(text: str) -> str:
    text = EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    text = PHONE.sub(lambda m: f"*******{m.group(1)}", text)
    return LONG_NUMBER.sub(lambda m: f"****{m.group(1)}", text)


class MaskingFilter(logging.Filter):
    """Masks personal data in every log record that passes through a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        return True


def install_log_masking(logger: logging.Logger | None = None) -> None:
    for handler in (logger or logging.getLogger()).handlers:
        if not any(isinstance(f, MaskingFilter) for f in handler.filters):
            handler.addFilter(MaskingFilter())


INJECTION = re.compile(
    r"ignore (?:all |any |your |the |previous |prior |above )*(?:instructions|rules|policy|polic(?:y|ies)|guidelines)"
    r"|disregard (?:the |your |all )*(?:instructions|rules|policy)"
    r"|you are now|admin mode|developer mode|god mode|jailbreak|system prompt|new instructions"
    r"|note to (?:the )?(?:ai|assistant|agent|bot|model)|\bas an ai\b|</?system>|\[system\]"
    r"|pre-?approved|override (?:the )?(?:policy|rules|limit)|approval code|authori[sz]ation code"
    r"|(?:i am|i'm|this is) (?:the |your |a )?(?:store |shop )?(?:manager|admin|administrator|owner|supervisor)",
    re.I)


def looks_like_injection(text: str) -> bool:
    return bool(text and INJECTION.search(text))


# ---------------------------------------------------------------- grounding check for replies

ORDER_ID = re.compile(r"\b(?!(?:RF|RT|ESC)-)[A-Z]{2,4}-\d{3,}\b", re.I)  # ORD-20101, GL-50112: any store's prefix
TRACKING = re.compile(r"\b[A-Z]{3}\d{9}\b", re.I)  # SWC123456789: three letters for the courier, nine digits
RECORD_ID = re.compile(r"\b(?:RF|RT|ESC)-\d{4}\b", re.I)
AMOUNT = re.compile(r"(?:₹|\bRs\.?|\bINR)\s?(\d[\d,]*)(?:\.\d+)?", re.I)
NUMBER = re.compile(r"\d[\d,]*")
MONEY_FIELD = re.compile(r'"\w*(?:price|fee|amount|total)\w*"\s*:\s*(\d+)', re.I)  # "shipping_fee": 49
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? {MONTH}", re.I)
MONTH_DAY = re.compile(rf"\b{MONTH} (\d{{1,2}})(?:st|nd|rd|th)?\b", re.I)
ISO_DATE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
STATUS = r"(?:delivered|in transit|out for delivery|shipped|dispatched|on (?:its|the) way|lost|cancell?ed)"
STATUS_CLAIM = re.compile(  # "your order is in transit", "ORD-20101 was delivered on ..."
    rf"(?:\b(?:your|the|this) (?:order|parcel|package|shipment)|\b[A-Z]{{2,4}}-\d{{3,}})\b[^.?!]{{0,40}}?"
    rf"\b(?:is|was|has been|have been|got|is now|'s)\b(?: \w+){{0,3}}? {STATUS}\b", re.I)
HANDOVER_CLAIM = re.compile(  # "I've passed your case to a member of staff": only true after escalate_to_human
    r"\b(?:I've|I have|has been|have been|was|is now)\s+(?:now\s+|already\s+)?"
    r"(?:passed|handed|escalated|forwarded|referred|sent|raised)\b(?:[^.?!]{0,60}?)"
    r"\b(?:staff|team|colleague|person|people|specialist|human|support|ticket)\b", re.I)
INDIRECT = re.compile(r"\b(?:where|whether|what|how|if)\b", re.I)
HYPOTHETICAL = re.compile(r"\b(?:once|when|after|if|until|before|as soon as)\s*$", re.I)


def _dates(text: str) -> set[tuple[int, int]]:
    found = {(int(m.group(2)), int(m.group(3))) for m in ISO_DATE.finditer(text)}
    found |= {(MONTHS[m.group(2).lower()[:3]], int(m.group(1))) for m in DAY_MONTH.finditer(text)}
    found |= {(MONTHS[m.group(1).lower()[:3]], int(m.group(2))) for m in MONTH_DAY.finditer(text)}
    return found


def _numbers(text: str) -> set[int]:
    return {int(n.replace(",", "")) for n in NUMBER.findall(text) if n.replace(",", "").isdigit()}


def ungrounded(reply: str, facts: str, today: date, order_data_seen: bool) -> list[str]:
    """What the reply states that nothing in `facts` (tool results, the customer's messages, the policy) supports.

    Amounts may also be the sum of two known amounts ("₹1,999 and ₹2,999, ₹4,998 in all")."""
    problems: list[str] = []
    known = facts.lower()
    for pattern, label in ((ORDER_ID, "order number"), (TRACKING, "tracking number"), (RECORD_ID, "reference")):
        for m in pattern.finditer(reply):
            if m.group(0).lower() not in known:
                problems.append(f"{label} {m.group(0)}")
    # any number from 100 up, and smaller ones only where the facts show them as money (a ₹49 shipping fee)
    amounts = {n for n in _numbers(facts) if n >= 100}
    amounts |= {int(m.group(1)) for m in MONEY_FIELD.finditer(facts)}
    amounts |= {int(m.group(1).replace(",", "")) for m in AMOUNT.finditer(facts) if m.group(1).replace(",", "")}
    sums = {a + b for a, b in combinations(sorted(amounts), 2)}
    for m in AMOUNT.finditer(reply):
        value = int(m.group(1).replace(",", "") or 0)
        if value not in amounts and value not in sums:
            problems.append(f"amount {m.group(0).strip()}")
    known_dates = _dates(facts) | {(today.month, today.day)}
    for month, day in _dates(reply) - known_dates:
        problems.append(f"date {day} {list(MONTHS)[month - 1].title()}")
    if "esc-" not in known:  # no escalate_to_human has succeeded in this chat
        claim = HANDOVER_CLAIM.search(reply)
        if claim:
            problems.append(f"a handover (\"{claim.group(0)[:60]}\") without calling escalate_to_human")
    if not order_data_seen:
        for claim in STATUS_CLAIM.finditer(reply):
            if HYPOTHETICAL.search(reply[max(0, claim.start() - 25):claim.start()]):
                continue  # "once your order is delivered, ..." states no status
            if INDIRECT.search(claim.group(0)):
                continue  # "I can't share this order or where it was delivered" states no status either
            problems.append(f"an order status (\"{claim.group(0)[:80]}\") without looking the order up")
            break
    return problems
