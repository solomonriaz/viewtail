"""SQLite answers the same queries from scratch after every batch."""

import random
import sqlite3
from collections import Counter

import pytest

from viewtail import Table

SQL = {
    "spent": """select c.city, count(*), sum(o.price), min(o.price), max(o.price)
                from orders o join customers c on o.customer = c.customer
                where o.price > 2 group by c.city""",
    "pairs": """select a.id, b.id from orders a join orders b on a.customer = b.customer
                where a.price < b.price""",
    "cities": "select distinct c.city from orders o join customers c on o.customer = c.customer",
    "nested": """select n, count(*) from (select customer, count(*) as n from orders group by customer)
                 group by n""",
}


def queries():
    orders, customers = Table("id", "customer", "price"), Table("customer", "city")
    both = orders.join(customers, on="customer")
    other = orders.select(id2="id", customer="customer", price2="price")
    return orders, customers, {
        "spent": both.where(lambda r: r["price"] > 2)
        .group("city", n="count", total=("sum", "price"), low=("min", "price"), high=("max", "price"))
        .view(),
        "pairs": orders.join(other, on="customer")
        .where(lambda r: r["price"] < r["price2"])
        .select(id="id", id2="id2")
        .view(),
        "cities": both.select(city="city").distinct().view(),
        "nested": orders.group("customer", n="count").group("n", customers="count").view(),
    }  # fmt: skip


@pytest.mark.parametrize("seed", range(30))
def test_every_batch_against_sqlite(seed):
    rng = random.Random(seed)
    orders, customers, views = queries()
    seen = {name: Counter() for name in views}
    for name, view in views.items():
        view.on_change = lambda changes, name=name: seen[name].update(changes)
    db = sqlite3.connect(":memory:")
    db.execute("create table orders (id primary key, customer, price)")
    db.execute("create table customers (customer primary key, city)")
    for _ in range(40):
        table, name, columns = rng.choice([(orders, "orders", 3), (customers, "customers", 2)])
        log, keys = [], set(table.rows)
        for _ in range(rng.randrange(1, 12)):
            key = rng.randrange(25 if table is orders else 6)
            if key in keys and rng.random() < 0.4:
                keys.discard(key)
                log.append(("delete", key))
                db.execute(f"delete from {name} where {table.columns[0]} = ?", (key,))
                continue
            keys.add(key)
            row = (
                (key, rng.randrange(6), rng.randrange(9))
                if columns == 3
                else (key, rng.choice("XYZ"))
            )
            log.append(("put", dict(zip(table.columns, row))))
            db.execute(f"insert or replace into {name} values ({','.join('?' * columns)})", row)
        table.apply(log)
        for query, view in views.items():
            truth = Counter(db.execute(SQL[query]).fetchall())
            assert Counter(tuple(r.values()) for r in view.rows()) == truth, query
            assert +seen[query] == truth and not -seen[query]  # the changes add up to the result


def test_a_view_never_shows_half_a_batch():
    """The self-join reaches the view on two ways. It must still change once per batch."""
    orders, _, views = queries()
    calls = []
    views["pairs"].on_change = calls.append
    orders.apply([("put", {"id": i, "customer": 1, "price": i}) for i in range(4)])
    assert len(calls) == 1 and len(calls[0]) == 6


def test_a_batch_that_changes_nothing_is_silent():
    orders, _, views = queries()
    orders.put(id=1, customer=1, price=5)
    views["nested"].on_change = lambda changes: pytest.fail("nothing changed")
    orders.apply([("delete", 1), ("put", {"id": 1, "customer": 1, "price": 5})])


def test_a_bad_batch_changes_nothing():
    orders, _, views = queries()
    orders.put(id=1, customer=1, price=5)
    for bad in [("delete", 7), ("put", {"id": 2}), ("drop", 1)]:
        with pytest.raises((KeyError, ValueError)):
            orders.apply([("delete", 1), bad])
    assert list(orders.rows) == [1] and len(views["nested"].rows()) == 1


def test_mistakes_in_a_query():
    table = Table("a", "b")
    for wrong in (
        lambda: table.group("c", n="count"),
        lambda: table.group("a", n=("median", "b")),
        lambda: table.join(Table("a", "b"), on="a"),
        lambda: table.select(x="nope"),
    ):
        with pytest.raises(ValueError):
            wrong()


def test_a_query_that_comes_too_late_is_refused():
    table = Table("id", "city")
    cities = table.group("city", n="count")
    view = cities.view()
    table.put(id=1, city="Rome")
    for late in (table.view, lambda: table.where(bool), cities.view, lambda: cities.join(Table("city"), "city")):  # fmt: skip
        with pytest.raises(ValueError, match="before"):
            late()
    table.delete(1)
    assert view.rows() == []
    assert table.view().rows() == []  # empty again, so nothing would be missed
