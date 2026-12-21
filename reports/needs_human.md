# 待人工确认

重算命令：`make corpus`。共 11 条；按「不超过语料 10%」最多可计入 35 条。

这些用例两个版本的输出稳定不同，但脚本无法判定修复版是否符合来源的预期。
确认哪一条的修复版结果正确，就把它的编号写进 `corpus/human_confirmed.txt`（每行一个）。

## cand-0008

COLLATE nocase index on a WITHOUT ROWID table malfunctions

- 原因：source gives no machine-checkable expected result
- 报告：https://www.sqlite.org/src/tktview/3182d3879020ef3b2e6db56be2470a0266d3c773
- 来源：https://github.com/sqlancer/bugs/blob/7a1e9edcaa63b04408c96b12777141485da3c714/bugs.json
- 来源注释：语句 5：only one row is fetched

```sql
CREATE TABLE test (c1 TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE INDEX index_0 ON test(c1 COLLATE NOCASE);
INSERT INTO test(c1) VALUES ('A');
INSERT INTO test(c1) VALUES ('a');
SELECT * FROM test;
```

分歧在第 5 条语句。

```text
出错版：
'a'
修复版：
'A'
'a'
```

## cand-0024

Index on non-existing column results in a fabricated value being fetched

- 原因：source gives no machine-checkable expected result
- 报告：https://www.sqlite.org/src/tktview/9b78184be266fd7084e9e8038ad631a21b37eb9e
- 来源：https://github.com/sqlancer/bugs/blob/7a1e9edcaa63b04408c96b12777141485da3c714/bugs.json
- 来源注释：语句 5：fetches C3|1 rather than a|1

```sql
CREATE TABLE t0(c1, c2);
INSERT INTO t0(c1, c2) VALUES  ('a', 1);
CREATE INDEX i0 ON t0("C3");
ALTER TABLE t0 RENAME COLUMN c1 TO c3;
SELECT DISTINCT * FROM t0;
```

分歧在第 5 条语句。

```text
出错版：
'C3',1
修复版：
'a',1
```

## cand-0053

WHERE clause erroneously influences value of fetched column from view

- 原因：source gives no machine-checkable expected result
- 报告：https://www.sqlite.org/src/tktview?name=c7a1171907
- 来源：https://github.com/sqlancer/bugs/blob/7a1e9edcaa63b04408c96b12777141485da3c714/bugs.json
- 来源注释：语句 4：expected: '', actual: Inf

```sql
CREATE TABLE t0(c0);
CREATE VIEW v0(c0) AS SELECT LOWER(CAST('1e500' AS TEXT)) FROM t0;
INSERT INTO t0(c0) VALUES (NULL);
SELECT v0.c0 FROM v0, t0 WHERE t0.rowid NOT IN (0, 0, v0.c0);
```

分歧在第 4 条语句。

```text
出错版：
Inf
修复版：
'1e500'
```

## cand-0055

DISTINCT malfunctions for IS NULL

- 原因：source gives no machine-checkable expected result
- 报告：https://www.sqlite.org/src/tktview?name=b86894020e
- 来源：https://github.com/sqlancer/bugs/blob/7a1e9edcaa63b04408c96b12777141485da3c714/bugs.json
- 来源注释：语句 5：unexpected: |1|a is not part of the result set

```sql
CREATE TABLE t0 (c0, c1 NOT NULL DEFAULT 1, c2, PRIMARY KEY (c0, c1));
INSERT INTO t0(c2) VALUES (NULL), (NULL), (NULL), (NULL), (NULL), (NULL), (NULL), (NULL), (NULL), (NULL), (NULL);
INSERT INTO t0(c2) VALUES ('a');
ANALYZE t0;
SELECT DISTINCT * FROM t0 WHERE NULL IS t0.c0;
```

分歧在第 5 条语句。

```text
出错版：
NULL,1,NULL
修复版：
NULL,1,NULL
NULL,1,'a'
```

## cand-0095

DISTINCT malfunctions for VIEW with virtual table

- 原因：source gives no machine-checkable expected result
- 报告：https://www.sqlite.org/src/tktview?name=7e59041f9c
- 来源：https://github.com/sqlancer/bugs/blob/7a1e9edcaa63b04408c96b12777141485da3c714/bugs.json
- 来源注释：语句 6：unexpected: 4 rows are fetched

```sql
CREATE TABLE t0(c0);
CREATE VIRTUAL TABLE vt0 USING fts5(c0);
INSERT INTO t0(c0) VALUES (1), (0);
INSERT INTO vt0(c0) VALUES (0), (0);
CREATE VIEW v0 AS SELECT DISTINCT t0.c0 FROM vt0, t0 ORDER BY vt0.rowid;
SELECT * FROM v0;
```

分歧在第 6 条语句。

```text
出错版：
1
0
1
0
修复版：
1
0
```

## cand-0127

MAX yields unexpected result for UTF-16

- 原因：source gives no machine-checkable expected result
- 报告：https://www.sqlite.org/src/tktview?name=1b8d726456
- 来源：https://github.com/sqlancer/bugs/blob/7a1e9edcaa63b04408c96b12777141485da3c714/bugs.json
- 来源注释：语句 4：윆；语句 5：1

```sql
PRAGMA encoding = 'UTF-16';
CREATE TABLE t0(c0 TEXT);
INSERT INTO t0(c0) VALUES ('윆'), (1);
SELECT MAX(CASE 1 WHEN 1 THEN t0.c0 END) FROM t0;
SELECT MAX(t0.c0) FROM t0;
```

分歧在第 4 条语句。

```text
出错版：
'윆'
修复版：
'1'
```

## cand-0231

Fix multiple problems with RETURNING on a DML statement against a view, all inspired by [forum:/forumpost/dc3b92cfa0|forum post dc3b92cfa0]. (1) Do not allow a RETURNING clause to trick the code gene…

- 原因：versions differ only outside the statements the source gives a result for
- 报告：https://sqlite.org/forum/forumpost/dc3b92cfa0
- 来源：https://github.com/sqlite/sqlite/commit/3cbf38c7832e234aab1848e32c104fe345e19e4f
- 回归测试预期：`4 1 1 15 4 2 1 15 4 4 1 15 4 1 2 15 4 2 2 15 4 4 2 15 4 1 4 15 4 2 4 15 4 4 4 15`

```sql
CREATE TABLE t1(a INT);
INSERT INTO t1(a) VALUES(1),(2),(4);
CREATE VIEW t2(b,c) AS SELECT * FROM t1 JOIN t1 A ORDER BY sum(0) OVER(PARTITION BY 0);
CREATE TRIGGER x1 INSTEAD OF UPDATE ON t2 BEGIN SELECT true; END;
SELECT * FROM t2;
UPDATE t2 SET c=99 WHERE b=4 RETURNING *;
SELECT *, nth_value(15,2) OVER() FROM t2, t1 WHERE b=4;
```

分歧在第 6 条语句。

```text
出错版：
NULL,99
NULL,99
NULL,99
修复版：
4,99
4,99
4,99
```

## cand-0239

Avoid assuming that an expression in an ON() clause that evaluates to zero implies that the query will return zero rows when the query contains a RIGHT JOIN. [forum:95849acbe1|Forum Post 95849acbe1].

- 原因：versions differ only outside the statements the source gives a result for
- 报告：https://sqlite.org/forum/forumpost/95849acbe1
- 来源：https://github.com/sqlite/sqlite/commit/0941ea8a62991ab5725ff729fd4d8cacce1434e1
- 回归测试预期：``

```sql
CREATE TABLE t0(w);
CREATE TABLE t1(x);
CREATE TABLE t2(y);
CREATE TABLE t3(z);
INSERT INTO t3 VALUES('t3val');
SELECT * FROM t1 INNER JOIN t2 ON (0) RIGHT OUTER JOIN t3;
SELECT * FROM t1 INNER JOIN t2 ON (0) FULL OUTER JOIN t3;
SELECT * FROM t3 LEFT JOIN t2 ON (0);
SELECT * FROM t0 RIGHT JOIN t1 INNER JOIN t2 ON (0) RIGHT JOIN t3
;
SELECT * FROM t0 RIGHT JOIN t1 INNER JOIN t2 ON (0)
;
```

分歧在第 6 条语句。

```text
出错版：
(无输出)
修复版：
NULL,NULL,'t3val'
```

## cand-0296

Fix an affinity problem caused by a USING or NATURAL JOIN on the LHS of a FULL JOIN. [forum:/forumpost/5028c785b6|Forum post 5028c785b6].

- 原因：versions differ only outside the statements the source gives a result for
- 报告：https://sqlite.org/forum/forumpost/5028c785b6
- 来源：https://github.com/sqlite/sqlite/commit/51e3f855b88835139bddf7367b6df4d488fcaee6
- 回归测试预期：`0`

```sql
CREATE TABLE t1(c0 INT);
CREATE TABLE t2(c0 BLOB);
CREATE TABLE t3(c0 BLOB);
CREATE TABLE t4(c4 BLOB);
INSERT INTO t1(c0) VALUES(0);
INSERT INTO t3(c0) VALUES('0');
SELECT * FROM t1 NATURAL LEFT JOIN t2 NATURAL JOIN t3;
SELECT * FROM t1 NATURAL LEFT JOIN t2 NATURAL JOIN t3 FULL JOIN t4 ON true;
SELECT * FROM (t1 NATURAL LEFT JOIN t2 NATURAL JOIN t3) FULL JOIN t4 ON true;
SELECT * 
  FROM (t1 NATURAL LEFT JOIN t2 NATURAL JOIN t3) AS qq FULL JOIN t4 ON true;
SELECT * FROM t3 NATURAL LEFT JOIN t2 NATURAL JOIN t1;
```

分歧在第 8 条语句。

```text
出错版：
(无输出)
修复版：
0,NULL
```

## cand-0361

Ensure that a write with REPLACE conflict resolution on an integer primary key column is handled after any IGNORE or FAIL conflicts, even if there is also an explicit "ON CONFLICT" clause unrelated t…

- 原因：versions differ only outside the statements the source gives a result for
- 报告：(无)
- 来源：https://github.com/sqlite/sqlite/commit/88b4e34fa994c4784e5472d40ba683300478a64e
- 回归测试预期：`1 10 100 2 20 200`

```sql
CREATE TABLE t(
    a INTEGER PRIMARY KEY ON CONFLICT REPLACE,
    b INT UNIQUE ON CONFLICT FAIL,
    c INT UNIQUE
  );
INSERT INTO t VALUES (1, 10, 100),(2, 20, 200);
INSERT INTO t VALUES (1, 20, 300) ON CONFLICT(c) DO NOTHING;
PRAGMA integrity_check;
SELECT * FROM t ORDER BY a;
```

分歧在第 4 条语句。

```text
出错版：
'wrong # of entries in index sqlite_autoindex_t_2'
'wrong # of entries in index sqlite_autoindex_t_1'
'row 1 missing from index sqlite_autoindex_t_2'
'row 1 missing from index sqlite_autoindex_t_1'
修复版：
'ok'
```

## cand-0364

Fix to the interaction between indexes-on-expressions, subtypes, and the unary "+" operator. This is a continuation of the prior fix from check-in [d75c08c8416bde3f]. This enhanced fix is prompted by…

- 原因：cannot evaluate the regression test's expected result
- 报告：(无)
- 来源：https://github.com/sqlite/sqlite/commit/22736272289590383a561ab16e29bcb0b1a116f8
- 回归测试预期：`[[1,2]]`

```sql
CREATE TABLE t1(x, y);
CREATE INDEX i1 ON t1( (addone(x)) );
CREATE INDEX i2 ON t1( ~(addone(x)) );
CREATE INDEX i2 ON t1( ~(addone(DISTINCT x)) );
DROP TABLE IF EXISTS t1;
CREATE TABLE t1(a INT, j TEXT);
INSERT INTO t1 VALUES(1,'{"x":[1,2]}');
SELECT json_array(json_extract(j,'$.x')) FROM t1 WHERE a=1;
SELECT json_array(+json_extract(j,'$.x')) FROM t1 WHERE a=1;
SELECT json_array(++json_extract(j,'$.x')) FROM t1 WHERE a=1;
CREATE INDEX ix ON t1(a, json_extract(j,'$.x'));
SELECT json_array(json_extract(j,'$.x')) FROM t1 WHERE a=1;
SELECT json_array(+json_extract(j,'$.x')) FROM t1 WHERE a=1;
```

分歧在第 13 条语句。

```text
出错版：
'["[1,2]"]'
修复版：
'[[1,2]]'
```
