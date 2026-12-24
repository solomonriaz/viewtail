"""Query results that stay up to date by reading only the changes.

A table is a bag of rows with counts, and a change is the same thing: +1 for a new row, -1 for a
deleted one. An update is both. Every operator turns changes of its input into changes of its output,
so a query over millions of rows is brought up to date by the few that changed. This is the
bookkeeping of DBSP (Budiu et al., 2023) for the most common parts of SQL.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from itertools import count as counter
from operator import itemgetter
from typing import Any

Row = tuple
Changes = dict[Row, int]


def _add(into: Changes, row: Row, count: int) -> None:
    total = into.get(row, 0) + count
    if total:
        into[row] = total
    else:
        into.pop(row, None)


_numbers = counter()


class Node:
    """A step in a query. Sends the changes of its output to the steps that read it."""

    def __init__(self, columns: Iterable[str], *inputs: Node) -> None:
        self.columns = tuple(columns)
        if len(set(self.columns)) != len(self.columns):
            raise ValueError(f"two columns have the same name in {self.columns}")
        if any(node.started() for node in inputs):  # it would only see what changes from now on
            raise ValueError("describe the query before the table gets its first rows")
        self.inputs = inputs
        self.readers: list[tuple[Node, int]] = []
        self.number = next(_numbers)  # a step is always made after its inputs
        for port, node in enumerate(inputs):
            node.readers.append((self, port))

    def started(self) -> bool:
        """Are there rows already in a table that this is made from?"""
        return any(node.started() for node in self.inputs)

    def step(self, port: int, changes: Changes) -> Changes:
        raise NotImplementedError

    def send(self, changes: Changes) -> None:
        """Runs every step below this one at most once, inputs first. When a batch reaches a step on
        two ways, it sees both at the same time and never a result in between."""
        waiting: dict[int, tuple[Node, dict[int, Changes]]] = {}
        order: list[int] = []

        def deliver(node: Node, out: Changes) -> None:
            for reader, port in node.readers if out else ():
                if reader.number not in waiting:
                    waiting[reader.number] = (reader, {})
                    heapq.heappush(order, reader.number)
                waiting[reader.number][1][port] = out

        deliver(self, changes)
        while order:
            node, inputs = waiting.pop(heapq.heappop(order))
            out: Changes = {}
            for port, batch in inputs.items():
                for row, count in node.step(port, batch).items():
                    _add(out, row, count)
            node.done(out)
            deliver(node, out)

    def done(self, changes: Changes) -> None:
        """Called with everything a batch changed here."""

    def _at(self, name: str) -> int:
        if name not in self.columns:
            raise ValueError(f"no column {name!r} in {self.columns}")
        return self.columns.index(name)

    def _dict(self, row: Row) -> dict[str, Any]:
        return dict(zip(self.columns, row))

    # The query language

    def where(self, test: Callable[[dict[str, Any]], bool]) -> Node:
        return _Map(self.columns, self, lambda row: row if test(self._dict(row)) else None)

    def select(self, **columns: str | Callable[[dict[str, Any]], Any]) -> Node:
        """Each column is a name from the input or a function of a row."""
        makers = [
            itemgetter(self._at(c)) if isinstance(c, str)
            else (lambda row, make=c: make(self._dict(row)))
            for c in columns.values()
        ]  # fmt: skip
        return _Map(columns, self, lambda row: tuple(make(row) for make in makers))

    def join(self, other: Node, on: str) -> Node:
        return _Join(self, other, on)

    def group(self, by: str | tuple[str, ...], **totals: tuple[str, str] | str) -> Node:
        """group("city", orders="count", spent=("sum", "price"), dearest=("max", "price"))"""
        return _Group(self, (by,) if isinstance(by, str) else tuple(by), totals)

    def distinct(self) -> Node:
        return _Distinct(self.columns, self)

    def view(self) -> View:
        return View(self.columns, self)


class Table(Node):
    """A source with a primary key, the first column."""

    def __init__(self, *columns: str) -> None:
        super().__init__(columns)
        self.rows: dict[Any, Row] = {}

    def started(self) -> bool:
        return bool(self.rows)

    def apply(self, log: Iterable[tuple[str, Any]]) -> None:
        """One batch of a change log: ("put", {...}) for new and changed rows, ("delete", key).
        Views see the batch as a whole and never a state in between."""
        changes: Changes = {}
        rows = dict[Any, Row | None]()
        for action, data in log:
            if action == "put":
                if data.keys() != set(self.columns):
                    raise ValueError(f"a row needs exactly the columns {self.columns}")
                key, row = data[self.columns[0]], tuple(data[c] for c in self.columns)
            elif action == "delete":
                key, row = data, None
            else:
                raise ValueError(f"unknown action {action!r}")
            old = rows[key] if key in rows else self.rows.get(key)
            if row is None and old is None:
                raise KeyError(f"cannot delete {key!r}, there is no such row")
            if old is not None:
                _add(changes, old, -1)
            if row is not None:
                _add(changes, row, +1)
            rows[key] = row
        for key, row in rows.items():
            if row is None:
                self.rows.pop(key, None)
            else:
                self.rows[key] = row
        self.send(changes)

    def put(self, **row: Any) -> None:
        self.apply([("put", row)])

    def delete(self, key: Any) -> None:
        self.apply([("delete", key)])


class _Map(Node):
    def __init__(self, columns: Iterable[str], source: Node, change: Callable[[Row], Row | None]) -> None:  # fmt: skip
        super().__init__(columns, source)
        self.change = change

    def step(self, port: int, changes: Changes) -> Changes:
        out: Changes = {}
        for row, count in changes.items():
            if (made := self.change(row)) is not None:
                _add(out, made, count)
        return out


class _Join(Node):
    def __init__(self, left: Node, right: Node, on: str) -> None:
        self.at = (left._at(on), right._at(on))
        super().__init__((*left.columns, *(c for c in right.columns if c != on)), left, right)
        self.sides: tuple[dict[Any, Changes], ...] = (defaultdict(dict), defaultdict(dict))

    def step(self, port: int, changes: Changes) -> Changes:
        """New rows here meet everything there. The other side answers for its own changes."""
        out: Changes = {}
        mine, theirs = self.sides[port], self.sides[1 - port]
        for row, count in changes.items():
            key = row[self.at[port]]
            _add(mine[key], row, count)
            if not mine[key]:
                del mine[key]
            for other, times in theirs.get(key, {}).items():
                left, right = (row, other) if port == 0 else (other, row)
                at = self.at[1]
                _add(out, (*left, *right[:at], *right[at + 1 :]), count * times)
        return out


class _Group(Node):
    def __init__(self, source: Node, by: tuple[str, ...], totals: Mapping[str, Any]) -> None:
        self.by = [source._at(name) for name in by]
        self.totals = []
        for what in totals.values():
            kind, column = (what, None) if isinstance(what, str) else what
            if kind not in ("count", "sum", "min", "max") or (kind == "count") != (column is None):
                raise ValueError(f"unknown total {what!r}")
            self.totals.append((kind, None if column is None else source._at(column)))
        super().__init__((*by, *totals), source)
        self.groups: dict[Row, list] = {}  # key -> [rows, one state per total]

    def _result(self, key: Row) -> Row | None:
        if key not in self.groups:
            return None
        rows, states = self.groups[key]
        return (*key, *(
            rows if kind == "count" else state if kind == "sum"
            else min(state) if kind == "min" else max(state)
            for (kind, _), state in zip(self.totals, states)
        ))  # fmt: skip

    def step(self, port: int, changes: Changes) -> Changes:
        touched: dict[Row, Row | None] = {}
        for row, count in changes.items():
            key = tuple(row[at] for at in self.by)
            if key not in touched:
                touched[key] = self._result(key)
            group = self.groups.setdefault(key, [0, [0 if k == "sum" else {} for k, _ in self.totals]])  # fmt: skip
            group[0] += count
            for i, (kind, at) in enumerate(self.totals):
                if kind == "sum":
                    group[1][i] += row[at] * count
                elif kind != "count":  # min and max must know the runner-up when the best leaves
                    _add(group[1][i], row[at], count)
            if group[0] == 0:
                del self.groups[key]
        out: Changes = {}
        for key, before in touched.items():
            after = self._result(key)
            if before is not None:
                _add(out, before, -1)
            if after is not None:
                _add(out, after, +1)
        return out


class _Distinct(Node):
    def __init__(self, columns: Iterable[str], source: Node) -> None:
        super().__init__(columns, source)
        self.counts: Changes = {}

    def step(self, port: int, changes: Changes) -> Changes:
        out: Changes = {}
        for row, count in changes.items():
            before = row in self.counts
            _add(self.counts, row, count)
            if (row in self.counts) != before:
                out[row] = -1 if before else 1
        return out


class View(Node):
    """The current result. `on_change` gets every batch of changes as it arrives."""

    def __init__(self, columns: Iterable[str], source: Node) -> None:
        super().__init__(columns, source)
        self.counts: Changes = {}
        self.on_change: Callable[[Changes], None] | None = None

    def step(self, port: int, changes: Changes) -> Changes:
        for row, count in changes.items():
            _add(self.counts, row, count)
        return changes

    def done(self, changes: Changes) -> None:
        if self.on_change and changes:
            self.on_change(changes)

    def rows(self) -> list[dict[str, Any]]:
        return [self._dict(row) for row, count in self.counts.items() for _ in range(count)]
