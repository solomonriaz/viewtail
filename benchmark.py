"""Updating a view against running the query again. Writes results.json."""

import json
import random
import sqlite3
import time

from viewtail import Table

ORDERS, CUSTOMERS, CITIES = 200_000, 20_000, 500
SQL = """select c.city, count(*), sum(o.price), max(o.price)
         from orders o join customers c on o.customer = c.customer group by c.city"""


def timed(work, times=1):
    best = float("inf")
    for _ in range(times):
        begin = time.perf_counter()
        work()
        best = min(best, time.perf_counter() - begin)
    return best


if __name__ == "__main__":
    rng = random.Random(0)

    def order(key):
        return {"id": key, "customer": rng.randrange(CUSTOMERS), "price": rng.randrange(1000)}

    orders, customers = Table("id", "customer", "price"), Table("customer", "city")
    view = (
        orders.join(customers, on="customer")
        .group("city", n="count", spent=("sum", "price"), dearest=("max", "price"))
        .view()
    )
    db = sqlite3.connect(":memory:")
    db.execute("create table orders (id integer primary key, customer integer, price integer)")
    db.execute("create table customers (customer integer primary key, city integer)")
    people = [{"customer": i, "city": i % CITIES} for i in range(CUSTOMERS)]
    first = [order(i) for i in range(ORDERS)]
    load = timed(lambda: (customers.apply(("put", p) for p in people), orders.apply(("put", o) for o in first)))  # fmt: skip
    db.executemany("insert into customers values (:customer, :city)", people)
    db.executemany("insert into orders values (:id, :customer, :price)", first)

    batches = []
    for size in (1, 10, 100, 1_000, 10_000, 100_000):
        times = []
        for _ in range(5 if size < 10_000 else 1):
            batch = [order(rng.randrange(ORDERS)) for _ in range(size)]
            times.append(timed(lambda batch=batch: orders.apply(("put", o) for o in batch)))
            db.executemany("insert or replace into orders values (:id, :customer, :price)", batch)
        again = timed(lambda: db.execute(SQL).fetchall(), 3)
        assert sorted(tuple(r.values()) for r in view.rows()) == sorted(db.execute(SQL))
        batches.append({"changed": size, "ms_update": round(1000 * min(times), 3), "ms_query_in_sqlite": round(1000 * again, 1)})  # fmt: skip
        print(batches[-1])
    with open("results.json", "w") as file:
        json.dump({"orders": ORDERS, "seconds_first_load": round(load, 1), "batches": batches}, file, indent=2)  # fmt: skip
    print("first load", round(load, 1))
