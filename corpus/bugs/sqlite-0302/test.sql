CREATE TABLE t0(a PRIMARY KEY,b TEXT AS ('2') UNIQUE);
INSERT INTO t0(a) VALUES(2);
SELECT * FROM t0 AS x JOIN t0 AS y
   WHERE x.b='2'
     AND (y.a=2 OR (x.b LIKE '2*' AND y.a=x.b));
SELECT typeof(b) FROM t1
;
SELECT typeof(b) FROM t1 INDEXED BY x2
;
DROP TABLE t1;
CREATE TABLE t1(
    x,
    a INT AS (x) VIRTUAL,
    b BLOB AS (x) VIRTUAL
  );
CREATE INDEX x2 ON t1(a);
INSERT INTO t1(x) VALUES(NULL),('1'),('xyz'),(2),(3.5);
SELECT quote(a) FROM t1 INDEXED BY x2;
EXPLAIN SELECT a FROM t1 INDEXED BY x2;
EXPLAIN SELECT b FROM t1 INDEXED BY x2;
CREATE TABLE v0(c1 INT, c2 AS (RAISE(IGNORE)));
CREATE TABLE t(a REAL, b AS (a) VIRTUAL);
INSERT INTO t(a) VALUES(1.0);
CREATE INDEX i ON t(b);
SELECT b, typeof(b) FROM t NOT INDEXED;
SELECT b, typeof(b) FROM t INDEXED BY i;
SELECT b, typeof(b) FROM t WHERE b = 1;
CREATE TABLE t25(a INT, b INT, g TEXT AS (a+0));
CREATE INDEX i25 ON t25(b, g);
INSERT INTO t25(a,b) VALUES(9,1),(10,1);
SELECT b, max(a+0), min(a+0), group_concat(typeof(a+0))
    FROM t25 NOT INDEXED GROUP BY b;
SELECT b, max(a+0), min(a+0), group_concat(typeof(a+0))
    FROM t25 INDEXED BY i25 GROUP BY b;
