"""Build a business's demo store from its demo.toml.

Everything is synthetic. Emails use example.com (reserved for examples), phone numbers start with +91 55 (not a
mobile range in India), and the couriers are invented. The data has two parts:

- orders: hand-written customers and orders, one or two per eval scenario, each in a precise state relative to the
  store's fixed date (an unopened item delivered 10 days ago, a parcel the courier lost, an order with a prompt
  injection in its notes...)
- background: random customers and orders from a fixed seed, so the store doesn't look empty and lookups have to
  pick the right order out of many.

The same business and seed always give the same database.
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

from .business import Business, load_business
from .store import Store


def _iso(value) -> str | None:
    return None if value is None else (value.isoformat() if isinstance(value, date) else str(value))


def seed(path: str | Path, business: Business | str = "kitebird", today: date | None = None) -> Store:
    """Create a fresh store database for `business` at `path` (an existing file is replaced)."""
    b = business if isinstance(business, Business) else load_business(business)
    demo = b.demo
    if not demo:
        raise ValueError(f"{b.name} has no demo.toml to seed from")
    path = Path(path)
    if path.exists():
        path.unlink()
    store = Store(path)
    bg = demo.get("background", {})
    rng = random.Random(bg.get("seed", 7))
    today = today or demo["today"]
    carriers = demo["carriers"]
    prices = {p["sku"]: p["price"] for p in demo["products"]}

    def phone() -> str:
        return f"+91 55{rng.randint(100, 999)} {rng.randint(10000, 99999)}"

    def address() -> str:
        return f"{rng.randint(1, 220)}, {rng.choice(demo['streets'])}"

    def tracking(carrier: int) -> str:
        return f"{carriers[carrier][1]}{rng.randint(100000000, 999999999)}"

    with store.tx() as c:
        c.execute("INSERT INTO meta VALUES ('today', ?)", (today.isoformat(),))
        c.execute("INSERT INTO meta VALUES ('business', ?)", (b.name,))
        c.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?)",
                      [(p["sku"], p["name"], p["category"], p["price"], int(p.get("final_sale", False)))
                       for p in demo["products"]])

        def add_order(cid, oid, items, status, placed, fee, payment, notes, ship):
            c.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (oid, cid, placed, status, payment, fee, notes))
            for sku, qty in items:
                c.execute("INSERT INTO order_items (order_id, sku, quantity, unit_price) VALUES (?, ?, ?, ?)",
                          (oid, sku, qty, prices[sku]))
            if ship:
                c.execute("INSERT INTO shipments VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (oid, *ship))

        seen = set()
        for o in demo.get("orders", []):
            if o["customer"] not in seen:
                seen.add(o["customer"])
                c.execute("INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)",
                          (o["customer"], o["name"], o["email"], o.get("phone") or phone(), address(), o["city"]))
            ship = None
            if o.get("ship_status"):
                carrier = o.get("carrier", 0)
                ship = (carriers[carrier][0], o.get("tracking") or tracking(carrier), o["ship_status"],
                        _iso(o.get("shipped")), _iso(o.get("expected")), _iso(o.get("delivered")),
                        o.get("last_event"))
            add_order(o["customer"], o["id"], o["items"], o["status"], _iso(o["placed"]), o.get("fee", 0),
                      o.get("payment", "UPI"), o.get("notes"), ship)

        item_id = {(r["order_id"], r["sku"]): r["id"] for r in
                   (dict(x) for x in c.execute("SELECT id, order_id, sku FROM order_items"))}
        for r in demo.get("past_returns", []):
            c.execute("INSERT INTO returns VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                      (r["id"], r["order"], item_id[(r["order"], r["sku"])], r["reason"], r["condition"],
                       r["status"], _iso(r["created"]), _iso(r["ship_back_by"])))
        for r in demo.get("past_refunds", []):
            c.execute("INSERT INTO refunds (id, order_id, item_ids, amount, reason, status, created_on) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (r["id"], r["order"], json.dumps([item_id[(r["order"], s)] for s in r["skus"]]), r["amount"],
                       r["reason"], r["status"], _iso(r["created"])))

        # background: random customers and orders
        if bg.get("customers"):
            names = rng.sample([(f, la) for f in bg["first_names"] for la in bg["last_names"]], bg["customers"])
            skus = [p["sku"] for p in demo["products"]]
            prefix = b.policy.store.order_prefix
            n = bg.get("first_order", 10001)
            for i, (first, last) in enumerate(names):
                cid = f"C-{bg.get('first_customer', 1001) + i}"
                c.execute("INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)",
                          (cid, f"{first} {last}", f"{first.lower()}.{last.lower()}@example.com", phone(),
                           address(), rng.choice(demo["cities"])))
                for _ in range(rng.randint(1, 5)):
                    age = rng.randint(0, 90)
                    placed = today - timedelta(days=age)
                    items = [(s, rng.choice([1, 1, 1, 2])) for s in rng.sample(skus, rng.choice([1, 1, 2, 3]))]
                    total = sum(prices[s] * q for s, q in items)
                    fee = bg.get("shipping_fee", 49) if total < bg.get("free_shipping_from", 999) else 0
                    carrier = rng.randint(0, len(carriers) - 1)
                    shipped = placed + timedelta(days=1)
                    expected = shipped + timedelta(days=rng.randint(3, 5))
                    if age <= 1:
                        status, ship = "placed", None
                    elif today < expected:
                        status = "shipped"
                        ship = (carriers[carrier][0], tracking(carrier), "in_transit", shipped.isoformat(),
                                expected.isoformat(), None,
                                f"In transit, last scanned {today - timedelta(days=1):%d %B}")
                    else:
                        status = "delivered"
                        delivered = min(expected, today)
                        ship = (carriers[carrier][0], tracking(carrier), "delivered", shipped.isoformat(),
                                expected.isoformat(), delivered.isoformat(), f"Delivered on {delivered:%d %B %Y}")
                    add_order(cid, f"{prefix}{n}", items, status, placed.isoformat(), fee,
                              rng.choice(demo["payments"]), None, ship)
                    n += 1
    return store
