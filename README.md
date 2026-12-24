# viewtail

[![tests](https://github.com/solomonriaz/viewtail/actions/workflows/tests.yml/badge.svg)](https://github.com/solomonriaz/viewtail/actions/workflows/tests.yml)

Query results that stay up to date. You describe a query once, feed it a log of changes, and only the parts of the result that change are worked out again. After one changed order out of 200,000, the result is correct again in 0.09 ms. Running the same query again in SQLite takes about 165 ms.

```python
from viewtail import Table

orders, customers = Table("id", "customer", "price"), Table("customer", "city")
spent = (
    orders.join(customers, on="customer")
    .group("city", n="count", total=("sum", "price"), highest=("max", "price"))
    .view()
)
customers.put(customer=7, city="Hangzhou")
orders.put(id=1, customer=7, price=20)
orders.put(id=1, customer=7, price=25)  # the order changed
print(spent.rows())  # [{'city': 'Hangzhou', 'n': 1, 'total': 25, 'highest': 25}]
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/results-dark.svg">
  <img src="assets/results-light.svg" alt="Updating beats running the query again until about 5% of orders change. Line chart: Milliseconds to get a correct result, with 200,000 orders. Both axes are logarithmic.">
</picture>

## Inspired by Alibaba Cloud

Alibaba's [Canal](https://github.com/alibaba/canal) reads the change log of a MySQL database, so that caches and search indexes can follow it. I liked the idea that a database already writes down everything you need to keep other things current. This project takes such a log and keeps whole query results current.

This is an independent project. It is not affiliated with Alibaba. The method of counting rows with positive and negative weights is described well in the [DBSP paper](https://arxiv.org/abs/2203.16684).

## How it works

A change is a row with a number: +1 for a row that appeared, -1 for a row that went away. An update is one of each. Every step of a query turns changes of its input into changes of its output:

- Filters and column choices handle each changed row alone.
- A join looks up only the partners of the changed rows.
- A group keeps a running count and sum. For `min` and `max` it keeps all values, because the largest one may be deleted.

A query can use the same table twice. The steps then run in an order that lets each one see a whole batch at once, so a view never shows a result that was only half updated.

## Results

From `results.json`, written by `python benchmark.py`. 200,000 orders joined with 20,000 customers and grouped into 500 cities.

| Changed orders | viewtail, update | SQLite, whole query again |
|---|---|---|
| 1 | 0.09 ms | 168 ms |
| 10 | 0.50 ms | 169 ms |
| 100 | 4.2 ms | 161 ms |
| 1,000 | 23 ms | 166 ms |
| 10,000 | 170 ms | 163 ms |
| 100,000 | 1,016 ms | 161 ms |

It stops being worth it once about 5% of the orders change at the same time. From there on, running the query again is faster.

The tests apply 1,200 random batches of changes to four queries and compare every result with SQLite's answer after every batch.

## Run it

```
git clone https://github.com/solomonriaz/viewtail
cd viewtail
pip install -e ".[dev]"
pytest
python benchmark.py
```

## Limitations

- Everything is in memory, including a copy of both sides of every join.
- A query has to be described before its tables get their first rows. Later, it is refused.
- It reads a log that you hand to it. It does not connect to MySQL.
- Joins match on one column, and there are no outer joins, no sorting and no limits.
- Sums of floating point numbers can drift a little after many updates. Whole numbers do not.

## License

MIT, for the code in this repository.
