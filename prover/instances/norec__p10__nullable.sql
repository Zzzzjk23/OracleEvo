-- instance: norec__p10__nullable
-- family: NoREC  template: norec  predicate: p10  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE ABS(c0) > 1;
-- q2
SELECT COALESCE(SUM(CASE WHEN ABS(c0) > 1 THEN 1 ELSE 0 END), 0) FROM t0;
