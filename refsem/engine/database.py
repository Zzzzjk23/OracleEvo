"""建表、建视图、改数据。索引只在 UNIQUE 且建在普通列上时保留其唯一性约束，其余忽略。"""
from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from refsem.common import SqlError, Unsupported, cell
from refsem.engine import expressions as E
from refsem.engine import values as V
from refsem.engine.expressions import Column, Scope
from refsem.engine.query import Env, Relation, only
from tools import run_sql

logging.getLogger("sqlglot").setLevel(logging.CRITICAL)


@dataclass
class ColumnDef:
    name: str
    affinity: str
    collation: str | None = None
    not_null: str | None = None          # 冲突处理方式；None 表示可空
    default: exp.Expression | None = None
    generated: exp.Expression | None = None


@dataclass
class Unique:
    columns: list                        # [(列下标, 排序规则)]
    conflict: str = "ABORT"


@dataclass
class Table:
    name: str
    columns: list
    without_rowid: bool = False
    rowid_column: int | None = None      # INTEGER PRIMARY KEY 的下标
    primary_key: list = field(default_factory=list)
    uniques: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    rows: list = field(default_factory=list)  # [rowid, [值]]

    def schema(self) -> list:
        out = [Column(self.name.lower(), c.name.lower(), c.affinity, c.collation, label=c.name)
               for c in self.columns]
        if not self.without_rowid:
            out.append(Column(self.name.lower(), "rowid", "INTEGER", None, hidden=True, is_rowid=True,
                              label="rowid"))
        return out

    def relation(self) -> Relation:
        if self.without_rowid:
            order = sorted(self.rows, key=lambda r: tuple(
                V.sort_key(r[1][i], coll) for i, coll in self.primary_key))
            return Relation(self.schema(), [list(v) for _, v in order])
        return Relation(self.schema(), [list(v) + [rid] for rid, v in sorted(self.rows, key=lambda r: r[0])])

    def column_index(self, name: str) -> int | None:
        return next((i for i, c in enumerate(self.columns) if c.name.lower() == name.lower()), None)


@dataclass
class View:
    select: exp.Expression
    columns: list


def parse(stmt: str) -> exp.Expression:
    text = run_sql._skip_trivia(stmt).strip().rstrip(";").strip()
    text = re.sub(r"^REPLACE\s+INTO\b", "INSERT OR REPLACE INTO", text, flags=re.I)
    if re.match(r"CREATE\b", text, re.I):  # sqlglot 解析不了不带类型的 GENERATED ALWAYS AS
        text = re.sub(r"\bGENERATED\s+ALWAYS\s+(?=AS\b)", "", text, flags=re.I)
    try:
        return sqlglot.parse_one(text, read="sqlite")
    except Exception as e:
        raise Unsupported(f"cannot parse: {str(e).splitlines()[0][:80]}") from None


_IGNORED = re.compile(r"(ANALYZE|REINDEX|VACUUM|EXPLAIN)\b", re.I)
# 改统计表只影响查询计划，不改变结果
_STATISTICS = re.compile(r"(INSERT\s+(OR\s+\w+\s+)?INTO|DELETE\s+FROM|UPDATE|DROP\s+TABLE(\s+IF\s+EXISTS)?)\s+"
                         r"(main\.)?sqlite_stat\d\b", re.I)
# 这些 PRAGMA 不改变查询结果
_HARMLESS_PRAGMAS = {
    "reverse_unordered_selects", "automatic_index", "synchronous", "journal_mode", "cache_size",
    "temp_store", "mmap_size", "page_size", "locking_mode", "threads", "secure_delete", "cell_size_check",
    "auto_vacuum", "optimize", "shrink_memory", "soft_heap_limit", "incremental_vacuum", "wal_checkpoint",
    "analysis_limit", "cache_spill", "busy_timeout", "wal_autocheckpoint", "checkpoint_fullfsync",
    "fullfsync", "query_only", "recursive_triggers",  # 触发器本身不支持，所以递归开关无影响
}


class Database:
    def __init__(self):
        self.tables: dict[str, Table] = {}
        self.views: dict[str, View] = {}
        self.indexes: dict[str, tuple[str, Unique | None]] = {}
        self.case_sensitive_like = False
        self._snapshot = None

    # ------------------------------------------------------------ 入口

    def execute(self, stmt: str) -> list:
        """执行一条语句，返回结果行（单元格元组）。"""
        text = run_sql._skip_trivia(stmt)
        if text.startswith("."):
            raise Unsupported(f"CLI command {text.split()[0]}")
        if _IGNORED.match(text) or _STATISTICS.match(text):
            return []
        if re.match(r"PRAGMA\b", text, re.I):
            return self._pragma(text)
        if re.match(r"(BEGIN|SAVEPOINT)\b", text, re.I):
            if re.match(r"SAVEPOINT", text, re.I):
                raise Unsupported("SAVEPOINT")
            self._snapshot = copy.deepcopy((self.tables, self.views, self.indexes))
            return []
        if re.match(r"(COMMIT|END)\b", text, re.I):
            self._snapshot = None
            return []
        if re.match(r"ROLLBACK\b", text, re.I):
            if self._snapshot is None or re.search(r"\bTO\b", text, re.I):
                raise Unsupported("ROLLBACK")
            self.tables, self.views, self.indexes = self._snapshot
            self._snapshot = None
            return []
        if re.match(r"CREATE\s+(UNIQUE\s+)?INDEX\b", text, re.I):
            self._create_index(text)
            return []
        if re.match(r"CREATE\s+(TEMP\s+|TEMPORARY\s+)?(VIRTUAL\s+TABLE|TRIGGER)\b", text, re.I):
            raise Unsupported("virtual table" if "VIRTUAL" in text[:40].upper() else "trigger")
        tree = parse(stmt)
        if isinstance(tree, (exp.Query, exp.Values)):
            env = Env(self)
            return [tuple(cell(v) for v in row) for row in env.run(tree, env.root_scope()).rows]
        if isinstance(tree, exp.Create):
            self._create(tree, text)
        elif isinstance(tree, exp.Insert):
            self._atomic(self._insert, tree)
        elif isinstance(tree, exp.Update):
            self._atomic(self._update, tree)
        elif isinstance(tree, exp.Delete):
            self._delete(tree)
        elif isinstance(tree, exp.Drop):
            self._drop(tree)
        elif isinstance(tree, exp.Alter):
            self._alter(tree)
        else:
            raise Unsupported(f"statement {type(tree).__name__}")
        return []

    def _atomic(self, action, tree) -> None:
        """语句中途报错时撤销它的全部修改（ON CONFLICT ABORT 的行为）。"""
        before = {name: [[rid, list(v)] for rid, v in t.rows] for name, t in self.tables.items()}
        try:
            action(tree)
        except SqlError:
            for name, rows in before.items():
                self.tables[name].rows = rows
            raise

    def _pragma(self, text: str) -> list:
        m = re.match(r"PRAGMA\s+(?:\w+\.)?(\w+)\s*(?:=\s*(.*?)|\((.*)\))?\s*;?\s*$", text, re.I | re.S)
        if not m:
            raise Unsupported("PRAGMA form")
        name = m.group(1).lower()
        value = (m.group(2) or m.group(3) or "").strip().strip("'\"").lower()
        if name == "case_sensitive_like":
            self.case_sensitive_like = value in ("1", "true", "on", "yes")
            return []
        if name == "foreign_keys" and value in ("0", "false", "off", "no"):
            return []
        if name in _HARMLESS_PRAGMAS and value:
            return []
        raise Unsupported(f"PRAGMA {name}")

    # ------------------------------------------------------------ DDL

    def _create_index(self, text: str) -> None:
        m = re.match(r"CREATE\s+(UNIQUE\s+)?INDEX\s+(IF\s+NOT\s+EXISTS\s+)?([\w\"`\[\]\.]+)\s+ON\s+"
                     r"([\w\"`\[\]]+)\s*\((.*)\)\s*(WHERE\b.*)?;?\s*$", text, re.I | re.S)
        if not m:
            return
        name = _unquote(m.group(3).split(".")[-1]).lower()
        table = self.tables.get(_unquote(m.group(4)).lower())
        if table is None:
            raise SqlError(f"no such table: {m.group(4)}")
        if name in self.indexes:
            if m.group(2):
                return
            raise SqlError(f"index {name} already exists")
        unique = None
        if m.group(1) and not m.group(6):
            columns = []
            for part in m.group(5).split(","):
                pm = re.fullmatch(r"\s*([\w\"`\[\]]+)(?:\s+COLLATE\s+(\w+))?(?:\s+(?:ASC|DESC))?\s*", part, re.I)
                i = table.column_index(_unquote(pm.group(1))) if pm else None
                if i is None:  # 表达式上的唯一索引：忽略
                    self.indexes[name] = (table.name.lower(), None)
                    return
                columns.append((i, V.collation_name(pm.group(2) or table.columns[i].collation)))
            unique = Unique(columns)
            seen = set()
            for _, values in table.rows:
                key = _unique_key(unique, values)
                if key is not None and key in seen:
                    raise SqlError("UNIQUE constraint failed")
                seen.add(key)
            table.uniques.append(unique)
        self.indexes[name] = (table.name.lower(), unique)

    def _create(self, tree: exp.Create, text: str) -> None:
        kind = str(tree.args.get("kind", "")).upper()
        target = tree.this
        table_node = target.this if isinstance(target, exp.Schema) else target
        name = table_node.name
        key = name.lower()
        db = table_node.args.get("db")
        if db is not None and db.name.lower() not in ("main", "temp"):
            raise Unsupported(f"schema {db.name}")
        if key in self.tables or key in self.views:
            if tree.args.get("exists"):
                return
            raise SqlError(f"table {name} already exists")
        if kind == "VIEW":
            only(tree, "this", "kind", "expression", "exists", "properties")
            columns = [c.name for c in target.expressions] if isinstance(target, exp.Schema) else []
            self.views[key] = View(tree.expression, columns)
            return
        if kind != "TABLE":
            raise Unsupported(f"CREATE {kind}")
        only(tree, "this", "kind", "expression", "exists", "properties")
        without_rowid = False
        for p in (tree.args.get("properties").expressions if tree.args.get("properties") else []):
            if isinstance(p, exp.WithoutRowidProperty):
                without_rowid = True
            elif not isinstance(p, exp.TemporaryProperty):
                raise Unsupported(f"table option {type(p).__name__}")
        if tree.expression is not None:
            env = Env(self)
            result = env.run(tree.expression, env.root_scope())
            columns = [ColumnDef(c.label or c.name, c.affinity or "BLOB") for c in result.columns]
            table = Table(name, columns)
            table.rows = [[i + 1, list(r)] for i, r in enumerate(result.rows)]
            self.tables[key] = table
            return
        if not isinstance(target, exp.Schema):
            raise Unsupported("CREATE TABLE form")
        self.tables[key] = build_table(name, target.expressions, without_rowid, text)

    def _drop(self, tree: exp.Drop) -> None:
        kind = str(tree.args.get("kind", "")).upper()
        targets = tree.args.get("tables") or [tree.this]
        for node in targets:
            key = node.name.lower()
            store = {"TABLE": self.tables, "VIEW": self.views, "INDEX": self.indexes}.get(kind)
            if store is None:
                raise Unsupported(f"DROP {kind}")
            if key not in store:
                if tree.args.get("exists"):
                    continue
                raise SqlError(f"no such {kind.lower()}: {node.name}")
            if kind == "INDEX":
                table, unique = store[key]
                if unique is not None and table in self.tables:
                    self.tables[table].uniques = [u for u in self.tables[table].uniques if u is not unique]
            del store[key]
            if kind == "TABLE":
                self.indexes = {n: v for n, v in self.indexes.items() if v[0] != key}

    def _alter(self, tree: exp.Alter) -> None:
        only(tree, "this", "kind", "actions", "exists")
        table = self._table(tree.this.name)
        if len(tree.args["actions"]) != 1:
            raise Unsupported("ALTER with several actions")
        action = tree.args["actions"][0]
        if self.views:
            raise Unsupported("ALTER TABLE with views present")
        if isinstance(action, exp.AlterRename):
            if table.checks or any(c.generated is not None for c in table.columns):
                raise Unsupported("RENAME of a table with expressions")
            del self.tables[table.name.lower()]
            old, table.name = table.name.lower(), action.this.name
            self.tables[table.name.lower()] = table
            self.indexes = {n: (table.name.lower() if t == old else t, u) for n, (t, u) in self.indexes.items()}
        elif isinstance(action, exp.RenameColumn):
            i = table.column_index(action.this.name)
            if i is None:
                raise SqlError("no such column")
            if table.checks or any(c.generated is not None for c in table.columns):
                raise Unsupported("RENAME COLUMN with expressions")
            table.columns[i].name = action.args["to"].name
        elif isinstance(action, exp.ColumnDef):
            column, constraints = column_def(action, "")
            if constraints or column.generated is not None:
                raise Unsupported("ADD COLUMN with constraints")
            value = self._default(column)
            table.columns.append(column)
            for _, values in table.rows:
                values.append(value)
        else:
            raise Unsupported(f"ALTER {type(action).__name__}")

    # ------------------------------------------------------------ DML

    def _table(self, name: str) -> Table:
        table = self.tables.get(name.lower())
        if table is None:
            if name.lower() in self.views:
                raise Unsupported("writing to a view")
            raise SqlError(f"no such table: {name}")
        return table

    def _default(self, column: ColumnDef):
        if column.default is None:
            return None
        env = Env(self)
        node = column.default
        if isinstance(node, exp.Column) and not node.table:  # DEFAULT abc 是字符串
            return V.apply_affinity(node.name, column.affinity)
        return V.apply_affinity(E.evaluate(node, env.root_scope()), column.affinity)

    def _row_scope(self, table: Table, rowid, values: list) -> Scope:
        env = Env(self)
        columns = table.schema()
        return Scope(columns, values + ([] if table.without_rowid else [rowid]), env)

    def _insert(self, tree: exp.Insert) -> None:
        only(tree, "this", "expression", "alternative", "default", "with_", "with", "ignore", "conflict")
        conflict = str(tree.args.get("alternative") or "").upper() or None
        upsert = tree.args.get("conflict")
        if upsert is not None:
            if str(upsert.args.get("action", "")).upper() != "DO NOTHING" or conflict:
                raise Unsupported("upsert")
            conflict = "DO NOTHING"
        target = tree.this
        if isinstance(target, exp.Schema):
            table = self._table(target.this.name)
            names = [c.name for c in target.expressions]
        else:
            table = self._table(target.name)
            names = [c.name for c in table.columns if c.generated is None]
        slots = []
        for n in names:
            i = table.column_index(n)
            if i is None:
                if n.lower() in ("rowid", "_rowid_", "oid") and not table.without_rowid:
                    slots.append("rowid")
                    continue
                raise SqlError(f"table {table.name} has no column named {n}")
            if table.columns[i].generated is not None:
                raise SqlError("cannot INSERT into generated column")
            slots.append(i)
        env = Env(self)
        with_ = tree.args.get("with_") or tree.args.get("with")
        if with_ is not None:
            env = env.with_ctes(with_, env.root_scope())
        if tree.args.get("default"):
            sources = [[]]
            slots = []
        else:
            source = tree.expression
            if isinstance(source, exp.Values):
                sources = [[E.evaluate(e, env.root_scope()) for e in t.expressions] for t in source.expressions]
            else:
                sources = env.run(source, env.root_scope()).rows
        for source in sources:
            if len(source) != len(slots):
                raise SqlError(f"{len(slots)} columns but {len(source)} values")
            values: list = [None] * len(table.columns)
            rowid = None
            given = set()
            for slot, v in zip(slots, source):
                if slot == "rowid":
                    rowid = v
                else:
                    values[slot] = v
                    given.add(slot)
            for i, c in enumerate(table.columns):
                if i not in given and c.generated is None:
                    values[i] = self._default(c)
            if table.rowid_column is not None and values[table.rowid_column] is not None:
                rowid = values[table.rowid_column]
            if rowid is not None:
                rowid = V.apply_affinity(rowid, "INTEGER")
                if not isinstance(rowid, int):
                    raise SqlError("datatype mismatch")
            else:
                rowid = max((r[0] for r in table.rows), default=0) + 1
                if rowid > V.INT_MAX:
                    raise Unsupported("random rowid allocation")
            self._store(table, rowid, values, conflict, None)

    def _store(self, table: Table, rowid: int, values: list, conflict: str | None, replacing) -> bool:
        """做类型亲和、生成列、约束检查后写入一行。replacing 是被 UPDATE 替换的旧行。"""
        if table.rowid_column is not None:
            values[table.rowid_column] = rowid
        for i, c in enumerate(table.columns):
            if c.generated is None:
                values[i] = V.apply_affinity(values[i], c.affinity)
        for _ in range(3):  # 生成列可以引用后面的生成列
            for i, c in enumerate(table.columns):
                if c.generated is not None:
                    v = E.evaluate(c.generated, self._row_scope(table, rowid, values))
                    values[i] = V.apply_affinity(v, c.affinity)
        for i, c in enumerate(table.columns):
            if c.not_null is not None and values[i] is None:
                how = c.not_null if conflict in (None, "DO NOTHING") else conflict
                if how == "IGNORE":
                    return False
                if how == "REPLACE" and c.default is not None:
                    values[i] = self._default(c)
                    continue
                raise SqlError(f"NOT NULL constraint failed: {table.name}.{c.name}")
        for check in table.checks:
            if V.truth(E.evaluate(check, self._row_scope(table, rowid, values))) is False:
                if conflict == "IGNORE":
                    return False
                raise SqlError("CHECK constraint failed")
        clashes = []
        for other in table.rows:
            if other is replacing:
                continue
            if not table.without_rowid and other[0] == rowid:
                clashes.append((other, "ABORT"))
                continue
            for unique in table.uniques:
                key = _unique_key(unique, values)
                if key is not None and key == _unique_key(unique, other[1]):
                    clashes.append((other, unique.conflict))
                    break
        if clashes:
            if conflict == "DO NOTHING":
                return False
            how = conflict or clashes[0][1]
            if how == "IGNORE":
                return False
            if how != "REPLACE":
                raise SqlError(f"UNIQUE constraint failed: {table.name}")
            doomed = {id(r) for r, _ in clashes}
            table.rows = [r for r in table.rows if id(r) not in doomed]
        if replacing is not None:
            replacing[0], replacing[1] = rowid, values
        else:
            table.rows.append([rowid, values])
        return True

    def _matching(self, table: Table, tree) -> list:
        where = tree.args.get("where")
        if where is None:
            return list(table.rows)
        return [r for r in table.rows
                if V.truth(E.evaluate(where.this, self._row_scope(table, r[0], r[1]))) is True]

    def _update(self, tree: exp.Update) -> None:
        only(tree, "this", "expressions", "where", "alternative")
        table = self._table(tree.this.name)
        conflict = str(tree.args.get("alternative") or "").upper() or None
        assignments = []
        for a in tree.expressions:
            if not isinstance(a, exp.EQ) or not isinstance(a.this, exp.Column):
                raise Unsupported("row value assignment")
            i = table.column_index(a.this.name)
            if i is None:
                if a.this.name.lower() not in ("rowid", "_rowid_", "oid") or table.without_rowid:
                    raise SqlError(f"no such column: {a.this.name}")
                i = "rowid"
            elif table.columns[i].generated is not None:
                raise SqlError("cannot UPDATE generated column")
            assignments.append((i, a.expression))
        planned = []
        for row in self._matching(table, tree):
            scope = self._row_scope(table, row[0], row[1])
            planned.append((row, [(i, E.evaluate(e, scope)) for i, e in assignments]))
        for row, changes in planned:
            if not any(r is row for r in table.rows):
                continue  # 已被 OR REPLACE 删掉
            rowid, values = row[0], list(row[1])
            for i, v in changes:
                if i == "rowid" or i == table.rowid_column:
                    v = V.apply_affinity(v, "INTEGER")
                    if not isinstance(v, int):
                        raise SqlError("datatype mismatch")
                    rowid = v
                else:
                    values[i] = v
            self._store(table, rowid, values, conflict, row)

    def _delete(self, tree: exp.Delete) -> None:
        only(tree, "this", "where")
        table = self._table(tree.this.name)
        doomed = {id(r) for r in self._matching(table, tree)}
        table.rows = [r for r in table.rows if id(r) not in doomed]


def _unquote(name: str) -> str:
    return name.strip().strip("\"`[]")


def _unique_key(unique: Unique, values: list):
    parts = [values[i] for i, _ in unique.columns]
    if any(p is None for p in parts):
        return None
    return tuple(V.sort_key(values[i], coll) for i, coll in unique.columns)


def column_def(node, text: str) -> tuple[ColumnDef, list]:
    """解析一个列定义，返回列和它的唯一性/检查约束。"""
    if isinstance(node, exp.Identifier):
        return ColumnDef(node.name, "BLOB"), []
    name = node.name
    kind = node.args.get("kind")
    column = ColumnDef(name, V.affinity_of_type(E.declared_type(kind)) if kind is not None else "BLOB")
    constraints = []
    for c in node.args.get("constraints") or []:
        k = c.kind
        if isinstance(k, exp.CollateColumnConstraint):
            column.collation = V.collation_name(k.this.name)
        elif isinstance(k, exp.NotNullColumnConstraint):
            if not k.args.get("allow_null"):
                column.not_null = str(k.args.get("on_conflict") or "ABORT").upper()
        elif isinstance(k, exp.DefaultColumnConstraint):
            column.default = k.this
        elif isinstance(k, exp.ComputedColumnConstraint):
            expression = k.this
            if isinstance(expression, exp.Collate) and isinstance(expression.this, exp.Paren):
                column.collation = V.collation_name(expression.expression.name)
                expression = expression.this
            column.generated = expression
        elif isinstance(k, exp.PrimaryKeyColumnConstraint):
            constraints.append(("primary", [(name, None)], bool(k.args.get("desc"))))
        elif isinstance(k, exp.UniqueColumnConstraint):
            constraints.append(("unique", [(name, None)], False))
        elif isinstance(k, exp.CheckColumnConstraint):
            constraints.append(("check", k.this, False))
        elif type(k).__name__ == "GeneratedAsIdentityColumnConstraint" and k.args.get("expression") is not None:
            column.generated = k.args["expression"]
        else:
            raise Unsupported(f"column constraint {type(k).__name__}")
    return column, constraints


def _key_columns(items: list) -> list:
    out = []
    for item in items:
        desc = False
        if isinstance(item, exp.Ordered):
            desc, item = bool(item.args.get("desc")), item.this
        collation = None
        if isinstance(item, exp.Collate):
            collation, item = item.expression.name, item.this
        if not isinstance(item, (exp.Column, exp.Identifier)):
            raise Unsupported("expression in key constraint")
        out.append((item.name, collation))
    return out


def build_table(name: str, definitions: list, without_rowid: bool, text: str) -> Table:
    if re.search(r"\bON\s+CONFLICT\b", text, re.I):
        raise Unsupported("ON CONFLICT clause in table definition")
    columns, constraints = [], []
    for d in definitions:
        if isinstance(d, (exp.ColumnDef, exp.Identifier)):
            column, own = column_def(d, text)
            columns.append(column)
            constraints.extend(own)
        elif isinstance(d, exp.PrimaryKey):
            constraints.append(("primary", _key_columns(d.expressions), False))
        elif isinstance(d, exp.UniqueColumnConstraint):
            constraints.append(("unique", _key_columns(d.this.expressions), False))
        elif isinstance(d, exp.CheckColumnConstraint):
            constraints.append(("check", d.this, False))
        else:
            raise Unsupported(f"table constraint {type(d).__name__}")
    table = Table(name, columns, without_rowid)
    primaries = [c for c in constraints if c[0] == "primary"]
    if len(primaries) > 1:
        raise SqlError("table has more than one primary key")
    for kind, content, desc in constraints:
        if kind == "check":
            table.checks.append(content)
            continue
        indexed = []
        for column_name, collation in content:
            i = table.column_index(column_name)
            if i is None:
                raise SqlError(f"no such column: {column_name}")
            indexed.append((i, V.collation_name(collation or columns[i].collation)))
        if kind == "primary":
            table.primary_key = indexed
            if without_rowid:
                for i, _ in indexed:
                    columns[i].not_null = columns[i].not_null or "ABORT"
            elif len(indexed) == 1 and not desc and _declared_integer(text, columns[indexed[0][0]].name):
                table.rowid_column = indexed[0][0]
                continue
        table.uniques.append(Unique(indexed))
    if without_rowid and not table.primary_key:
        raise SqlError(f"PRIMARY KEY missing on table {name}")
    return table


def _declared_integer(text: str, column: str) -> bool:
    """只有声明类型恰好是 INTEGER 的主键才是 rowid 的别名（sqlglot 不区分 INT 和 INTEGER）。"""
    return re.search(rf"[(,]\s*[\"`\[]?{re.escape(column)}[\"`\]]?\s+INTEGER\b", text, re.I) is not None
