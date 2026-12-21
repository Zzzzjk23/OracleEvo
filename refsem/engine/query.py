"""查询求值：FROM/连接、WHERE、分组聚合、结果列、DISTINCT、ORDER BY、LIMIT、复合查询、CTE。

按语义直接执行（嵌套循环），不做任何优化。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from sqlglot import exp

from refsem.common import SqlError, Unsupported
from refsem.engine import expressions as E
from refsem.engine import values as V
from refsem.engine.expressions import Column, Scope, SourceColumn
from refsem.engine.functions import aggregate_argument

MAX_ROWS = 20000
MAX_RECURSION = 1000


@dataclass
class Relation:
    columns: list  # list[Column]
    rows: list     # list[list]


def only(node, *allowed) -> None:
    """节点上出现没处理的子句时拒绝，避免静默忽略。"""
    for key, value in node.args.items():
        if key not in allowed and value not in (None, False, []):
            raise Unsupported(f"{type(node).__name__} with {key}")


class Env:
    """一次求值可见的名字：数据库里的表和视图，加上外层的 CTE。"""

    def __init__(self, db, ctes: dict | None = None, depth: int = 0):
        self.db = db
        self.ctes = ctes or {}
        self.depth = depth

    def child(self, ctes: dict) -> "Env":
        return Env(self.db, ctes, self.depth)

    def root_scope(self) -> Scope:
        return Scope([], [], self)

    def static_columns(self, node, scope: Scope) -> list:
        return self.run(node, scope).columns

    # ------------------------------------------------------------ 名字解析

    def table(self, name: str, scope: Scope) -> Relation:
        """FROM 里的一个名字：CTE、视图或基表。"""
        key = name.lower()
        if key in self.ctes:
            cte = self.ctes[key]
            if cte is None:
                raise Unsupported("recursive reference form")
            return cte() if callable(cte) else cte
        view = self.db.views.get(key)
        if view is not None:
            if self.depth > 20:
                raise SqlError("view is circularly defined")
            env = Env(self.db, {}, self.depth + 1)
            result = env.run(view.select, env.root_scope())
            names = view.columns or [c.name for c in result.columns]
            if len(names) != len(result.columns):
                raise SqlError("view column count mismatch")
            columns = [replace(c, name=n.lower(), label=n, table=key) for c, n in zip(result.columns, names)]
            return Relation(columns, result.rows)
        table = self.db.tables.get(key)
        if table is None:
            if key.startswith("sqlite_"):
                raise Unsupported(f"system table {key}")
            raise SqlError(f"no such table: {name}")
        return table.relation()

    # ------------------------------------------------------------ 查询

    def run(self, node, scope: Scope) -> Relation:
        env = self
        with_ = node.args.get("with_") or node.args.get("with")
        if with_ is not None:
            env = self.with_ctes(with_, scope)
        outer = Scope(scope.columns, scope.row, env, scope.parent, scope.group, scope.aliases)
        if isinstance(node, exp.Select):
            return env.select(node, outer)
        if isinstance(node, exp.SetOperation):
            return env.compound(node, outer)
        if isinstance(node, exp.Values):
            return env.values(node, outer)
        if isinstance(node, exp.Subquery):
            only(node, "this", "with_", "with")
            return env.run(node.this, outer)
        raise Unsupported(f"query {type(node).__name__}")

    def with_ctes(self, with_: exp.With, scope: Scope) -> "Env":
        env = self.child(dict(self.ctes))
        for cte in with_.expressions:
            only(cte, "this", "alias", "materialized", "scalar")
            name = cte.alias.lower()
            columns = [c.name for c in cte.args["alias"].args.get("columns", [])]
            body = cte.this
            if any(t.name.lower() == name for t in body.find_all(exp.Table)):
                env.ctes[name] = env.recursive(name, columns, body, scope)
            else:
                env.ctes[name] = env._lazy(name, columns, body, scope)
        return env

    def _lazy(self, name: str, columns: list, body, scope: Scope):
        frozen = self.child(dict(self.ctes))

        def build() -> Relation:
            result = frozen.run(body, Scope(scope.columns, scope.row, frozen, scope.parent))
            return _rename(result, name, columns)

        return build

    def recursive(self, name: str, columns: list, body, scope: Scope) -> Relation:
        if not isinstance(body, exp.Union):
            raise SqlError("circular reference")
        only(body, "this", "expression", "distinct", "limit", "offset")
        distinct = bool(body.args.get("distinct"))
        env = self.child({**self.ctes, name: None})
        anchor = env.run(body.this, Scope(scope.columns, scope.row, env, scope.parent))
        anchor = _rename(anchor, name, columns)
        result, queue, seen = [], list(anchor.rows), set()
        limit = _limit_value(body.args.get("limit"), scope, -1)
        if body.args.get("offset") is not None:
            raise Unsupported("OFFSET in recursive CTE")
        while queue and (limit < 0 or len(result) < limit):
            row = queue.pop(0)
            if distinct:
                key = _row_key(row, anchor.columns)
                if key in seen:
                    continue
                seen.add(key)
            result.append(row)
            if len(result) > MAX_RECURSION:
                raise Unsupported("recursive CTE too large")
            step = self.child({**self.ctes, name: Relation(anchor.columns, [row])})
            queue.extend(step.run(body.expression, Scope(scope.columns, scope.row, step, scope.parent)).rows)
        return Relation(anchor.columns, result)

    def values(self, node: exp.Values, scope: Scope) -> Relation:
        rows = [[E.evaluate(e, scope) for e in t.expressions] for t in node.expressions]
        if len({len(r) for r in rows}) > 1:
            raise SqlError("all VALUES must have the same number of terms")
        columns = [Column(None, f"column{i + 1}", label=f"column{i + 1}") for i in range(len(rows[0]))]
        return Relation(columns, rows)

    # ------------------------------------------------------------ 复合查询

    def compound(self, node, scope: Scope) -> Relation:
        only(node, "this", "expression", "distinct", "order", "limit", "offset", "with_", "with")
        parts = flatten_compound(node)
        result = self.run(parts[0], scope)
        columns = result.columns
        rows = result.rows
        for op, distinct, operand in parts[1]:
            right = self.run(operand, scope)
            if len(right.columns) != len(columns):
                raise SqlError("SELECTs to the left and right do not have the same number of result columns")
            if op is exp.Union:
                rows = rows + right.rows
                if distinct:
                    rows = _distinct(rows, columns)
            else:
                if not distinct:
                    raise Unsupported("INTERSECT/EXCEPT ALL")
                keys = {_row_key(r, columns) for r in right.rows}
                keep = op is exp.Intersect
                rows = [r for r in _distinct(rows, columns) if (_row_key(r, columns) in keys) is keep]
        order = node.args.get("order")
        if order is not None:
            terms = []
            for ordered in order.expressions:
                target, collation = _strip_collate(ordered.this)
                index = _output_index(target, columns, None)
                if index is None:
                    raise Unsupported("ORDER BY expression on a compound select")
                terms.append((index, collation or columns[index].collation or "BINARY", ordered))
            for index, collation, ordered in reversed(terms):
                rows = _sort(rows, [r[index] for r in rows], collation, ordered)
        return Relation(columns, _apply_limit(rows, node, scope))

    # ------------------------------------------------------------ SELECT

    def select(self, node: exp.Select, scope: Scope) -> Relation:
        only(node, "expressions", "from_", "from", "joins", "where", "group", "having", "order", "limit",
             "offset", "distinct", "with_", "with")
        source = self.source(node, scope)
        projections = self.expand(node.expressions, source.columns)
        aliases = {p.alias.lower(): p.this for p in projections if isinstance(p, exp.Alias)}
        base = Scope(source.columns, [], self, scope if scope.columns or scope.parent or scope.aliases else None,
                     None, aliases)
        rows = source.rows
        where = node.args.get("where")
        if where is not None:
            if E.find_aggregates(where.this):
                raise SqlError("misuse of aggregate")
            rows = [r for r in rows if V.truth(E.evaluate(where.this, base.with_row(r))) is True]

        order = node.args.get("order")
        having = node.args.get("having")
        group = node.args.get("group")
        wanted = [*projections, *([having.this] if having is not None else []),
                  *(o.this for o in (order.expressions if order is not None else []))]
        aggregates = [a for w in wanted for a in E.find_aggregates(w)]
        if group is None and not any(E.find_aggregates(p) for p in projections) and having is None:
            contexts = [base.with_row(r) for r in rows]
        else:
            contexts = self.groups(node, rows, base, projections, aggregates)
            if having is not None:
                contexts = [c for c in contexts if V.truth(E.evaluate(having.this, c)) is True]

        columns = [self.output_column(p, base, source.columns) for p in projections]
        output = [[E.evaluate(p, c) for p in projections] for c in contexts]
        if len(output) > MAX_ROWS:
            raise Unsupported("result too large")
        paired = list(zip(output, contexts))
        distinct = node.args.get("distinct")
        if distinct is not None:
            only(distinct)
            seen, unique = set(), []
            for row, ctx in paired:
                key = _row_key(row, columns)
                if key not in seen:
                    seen.add(key)
                    unique.append((row, ctx))
            paired = unique
        if order is not None:
            only(order, "expressions")
            for ordered in reversed(order.expressions):
                only(ordered, "this", "desc", "nulls_first")
                target, collation = _strip_collate(ordered.this)
                index = _output_index(target, columns, projections)
                if index is not None:
                    keys = [row[index] for row, _ in paired]
                    collation = collation or columns[index].collation or "BINARY"
                else:
                    keys = [E.evaluate(ordered.this, ctx) for _, ctx in paired]
                    collation = collation or E.collation_for(base, ordered.this)
                paired = _sort(paired, keys, collation, ordered)
        return Relation(columns, _apply_limit([row for row, _ in paired], node, scope))

    def source(self, node: exp.Select, scope: Scope) -> Relation:
        from_ = node.args.get("from_") or node.args.get("from")
        if from_ is None:
            if node.args.get("joins"):
                raise Unsupported("JOIN without FROM")
            return Relation([], [[]])
        relation = self.from_item(from_.this, scope)
        for join in node.args.get("joins") or []:
            relation = self.join(relation, join, scope)
        return relation

    def from_item(self, item, scope: Scope) -> Relation:
        if isinstance(item, exp.Table):
            only(item, "this", "alias", "db", "indexed", "joins")
            if not isinstance(item.this, exp.Identifier):
                raise Unsupported("table-valued function")
            db = item.args.get("db")
            if db is not None and db.name.lower() not in ("main", "temp"):
                raise Unsupported(f"schema {db.name}")
            relation = self.table(item.name, scope)
            alias = (item.alias or item.name).lower()
            relation = Relation([replace(c, table=alias) for c in relation.columns], relation.rows)
            for join in item.args.get("joins") or []:
                relation = self.join(relation, join, scope)
            return relation
        if isinstance(item, exp.Subquery):
            only(item, "this", "alias", "joins")
            inner = item.this
            alias = item.alias.lower() or None
            if isinstance(inner, (exp.Table, exp.Subquery)):  # 括号里的连接
                relation = self.from_item(inner, scope)
                for join in item.args.get("joins") or []:
                    relation = self.join(relation, join, scope)
                if alias:
                    relation = Relation([replace(c, table=alias) for c in relation.columns], relation.rows)
                return relation
            result = self.run(inner, scope)
            return Relation([replace(c, table=alias, hidden=False) for c in result.columns], result.rows)
        if isinstance(item, exp.Values):
            result = self.values(item, scope)
            alias = item.alias.lower() or None
            if alias == "_values":
                alias = None
            return Relation([replace(c, table=alias) for c in result.columns], result.rows)
        raise Unsupported(f"FROM item {type(item).__name__}")

    def join(self, left: Relation, join: exp.Join, scope: Scope) -> Relation:
        only(join, "this", "on", "using", "method", "side", "kind")
        right = self.from_item(join.this, scope)
        method = str(join.args.get("method") or "").upper()
        side = str(join.args.get("side") or "").upper()
        kind = str(join.args.get("kind") or "").upper()
        if method not in ("", "NATURAL") or side not in ("", "LEFT", "RIGHT", "FULL") \
                or kind not in ("", "INNER", "OUTER", "CROSS"):
            raise Unsupported(f"{method} {side} {kind} JOIN")
        using = [u.name.lower() for u in join.args.get("using") or []]
        if method == "NATURAL":
            left_names = {c.name for c in left.columns if not c.hidden and not c.is_rowid}
            using = [c.name for c in right.columns if not c.is_rowid and not c.hidden and c.name in left_names]
        pairs = []
        right_columns = list(right.columns)
        for name in using:
            li = next((i for i, c in enumerate(left.columns) if c.name == name and not c.hidden and not c.is_rowid), None)
            ri = next((i for i, c in enumerate(right.columns) if c.name == name and not c.is_rowid), None)
            if li is None or ri is None:
                raise SqlError(f"cannot join using column {name}")
            pairs.append((li, ri))
            right_columns[ri] = replace(right_columns[ri], hidden=True)
        columns = left.columns + right_columns
        on = join.args.get("on")
        joined = Scope(columns, [], self, scope if scope.columns or scope.parent else None)

        def matches(row: list) -> bool:
            for li, ri in pairs:
                a, b = row[li], row[len(left.columns) + ri]
                lc, rc = left.columns[li], right.columns[ri]
                aff = V.comparison_affinity(lc.affinity, rc.affinity)
                if V.compare(V.apply_affinity(a, aff), V.apply_affinity(b, aff),
                             lc.collation or "BINARY") != 0:
                    return False
            if on is not None:
                return V.truth(E.evaluate(on, joined.with_row(row))) is True
            return True

        if len(left.rows) * max(len(right.rows), 1) > MAX_ROWS * 10:
            raise Unsupported("join too large")
        rows, right_matched = [], [False] * len(right.rows)
        for lrow in left.rows:
            hit = False
            for j, rrow in enumerate(right.rows):
                row = lrow + rrow
                if matches(row):
                    rows.append(row)
                    hit = right_matched[j] = True
            if not hit and side in ("LEFT", "FULL"):
                rows.append(lrow + [None] * len(right.columns))
        if side in ("RIGHT", "FULL"):
            for j, rrow in enumerate(right.rows):
                if not right_matched[j]:
                    padded = [None] * len(left.columns)
                    for li, ri in pairs:
                        padded[li] = rrow[ri]
                    rows.append(padded + rrow)
        if len(rows) > MAX_ROWS:
            raise Unsupported("join result too large")
        return Relation(columns, rows)

    # ------------------------------------------------------------ 结果列与分组

    def expand(self, expressions: list, columns: list) -> list:
        """展开 * 和 t.*。展开出的列引用带上在来源中的位置。"""
        out = []
        for e in expressions:
            if isinstance(e, exp.Star):
                only(e)
                chosen = [(i, c) for i, c in enumerate(columns) if not c.hidden and not c.is_rowid]
                if not chosen:
                    raise SqlError("no tables specified")
            elif isinstance(e, exp.Column) and isinstance(e.this, exp.Star):
                table = e.table.lower()
                chosen = [(i, c) for i, c in enumerate(columns) if c.table == table and not c.is_rowid]
                if not chosen:
                    raise SqlError(f"no such table: {table}")
            else:
                out.append(e)
                continue
            out.extend(SourceColumn(this=exp.to_identifier(c.label or c.name), index=i) for i, c in chosen)
        return out

    def output_column(self, projection, scope: Scope, source: list) -> Column:
        if isinstance(projection, SourceColumn):
            c = source[projection.args["index"]]
            return Column(None, c.name, c.affinity, c.collation, label=c.label or c.name)
        if isinstance(projection, exp.Alias):
            label, inner = projection.alias, projection.this
        else:
            inner = projection
            label = inner.name if isinstance(inner, exp.Column) else inner.sql(dialect="sqlite")
        probe = scope.with_row([None] * len(scope.columns))
        probe.aliases = {}
        collation = E._explicit_collation(inner) or E._column_collation(inner, probe)
        return Column(None, label.lower(), E.affinity(inner, probe), collation, label=label)

    def groups(self, node, rows: list, base: Scope, projections: list, aggregates: list) -> list:
        group = node.args.get("group")
        if group is None:
            buckets = [rows]
        else:
            only(group, "expressions")
            keyed: dict = {}
            terms = []
            for g in group.expressions:
                if isinstance(g, exp.Literal) and not g.is_string:
                    n = int(g.this)
                    if not 1 <= n <= len(projections):
                        raise SqlError("GROUP BY term out of range")
                    g = projections[n - 1]
                terms.append((g, E.collation_for(base, g)))
            for r in rows:
                s = base.with_row(r)
                key = tuple(V.sort_key(E.evaluate(g, s), coll) for g, coll in terms)
                keyed.setdefault(key, []).append(r)
            buckets = [keyed[k] for k in sorted(keyed)]
        extremes = [a for a in aggregates if isinstance(a, (exp.Min, exp.Max))]
        out = []
        for bucket in buckets:
            if bucket:
                representative = bucket[0]
                if len(extremes) == 1:  # 裸列取达到 min/max 的那一行
                    arg = aggregate_argument(extremes[0])[0]
                    scored = [(E.evaluate(arg, base.with_row(r)), r) for r in bucket]
                    scored = [(v, r) for v, r in scored if v is not None]
                    if scored:
                        coll = E.collation_for(base, arg)
                        pick = max if isinstance(extremes[0], exp.Max) else min
                        representative = pick(scored, key=lambda p: V.sort_key(p[0], coll))[1]
            else:
                representative = [None] * len(base.columns)
            context = base.with_row(representative)
            context.group = bucket
            out.append(context)
        return out


def _rename(result: Relation, name: str, columns: list) -> Relation:
    names = columns or [c.label or c.name for c in result.columns]
    if len(names) != len(result.columns):
        raise SqlError(f"table {name} has {len(result.columns)} values for {len(names)} columns")
    return Relation([replace(c, table=name, name=n.lower(), label=n) for c, n in zip(result.columns, names)],
                    result.rows)


def flatten_compound(node) -> tuple:
    """按 SQLite 的从左到右结合重排复合查询。

    sqlglot 让 INTERSECT 结合得更紧，并为此插入 Subquery 包装；SQLite 里复合查询的分支
    不能带括号，所以按中序把整棵树摊平即可。返回 (第一个分支, [(运算, 是否去重, 分支)])。
    """
    first = None
    rest: list = []
    pending = None

    def visit(n):
        nonlocal first, pending
        if isinstance(n, exp.Subquery) and isinstance(n.this, exp.SetOperation) and not n.alias:
            n = n.this
        if isinstance(n, exp.SetOperation):
            if n is not node:
                only(n, "this", "expression", "distinct")
            visit(n.this)
            pending = (type(n), bool(n.args.get("distinct")))
            visit(n.expression)
        elif first is None:
            first = n
        else:
            rest.append((*pending, n))

    visit(node)
    return first, rest


def _row_key(row: list, columns: list) -> tuple:
    return tuple(V.sort_key(v, c.collation or "BINARY") for v, c in zip(row, columns))


def _distinct(rows: list, columns: list) -> list:
    """复合查询去重：相等的行保留后出现的那一个（SQLite 的实际行为，如 1 和 1.0）。"""
    seen: dict = {}
    for r in rows:
        seen[_row_key(r, columns)] = r
    return [seen[k] for k in sorted(seen)]


def _strip_collate(node) -> tuple:
    collation = None
    while isinstance(node, (exp.Collate, exp.Paren)):
        if isinstance(node, exp.Collate) and collation is None:
            collation = V.collation_name(node.expression.name)
        node = node.this
    return node, collation


def _output_index(target, columns: list, projections: list | None) -> int | None:
    """ORDER BY 项指向结果列时返回下标：序号、别名或与某结果表达式相同。"""
    if isinstance(target, exp.Literal) and not target.is_string and target.this.isdigit():
        n = int(target.this)
        if not 1 <= n <= len(columns):
            raise SqlError("ORDER BY term out of range")
        return n - 1
    if isinstance(target, exp.Column) and not target.table:
        name = target.name.lower()
        if projections is None:
            return next((i for i, c in enumerate(columns) if c.name == name), None)
        return next((i for i, p in enumerate(projections)
                     if isinstance(p, exp.Alias) and p.alias.lower() == name), None)
    if projections is not None:
        return next((i for i, p in enumerate(projections) if p == target), None)
    return None


def _sort(items: list, keys: list, collation: str, ordered) -> list:
    desc = bool(ordered.args.get("desc"))
    nulls_first = ordered.args.get("nulls_first")
    nulls_first = (not desc) if nulls_first is None else bool(nulls_first)
    present = [(V.sort_key(k, collation), i) for i, k in enumerate(keys) if k is not None]
    present.sort(key=lambda p: p[0], reverse=desc)
    nulls = [i for i, k in enumerate(keys) if k is None]
    order = nulls + [i for _, i in present] if nulls_first else [i for _, i in present] + nulls
    return [items[i] for i in order]


def _limit_value(node, scope: Scope, default: int) -> int:
    if node is None:
        return default
    v = E.evaluate(node.expression, scope.env.root_scope())
    v = V.apply_affinity(v, "INTEGER")
    if not isinstance(v, int):
        raise SqlError("datatype mismatch")
    return v


def _apply_limit(rows: list, node, scope: Scope) -> list:
    limit = _limit_value(node.args.get("limit"), scope, -1)
    offset = max(_limit_value(node.args.get("offset"), scope, 0), 0)
    rows = rows[offset:]
    return rows if limit < 0 else rows[:limit]
