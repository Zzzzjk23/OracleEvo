-- instance: norec__p05__nullable
-- family: NoREC  template: norec  predicate: p05  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE NOT (c0 = 1 OR c1 = 2);
-- q2
SELECT COALESCE(SUM(CASE WHEN NOT (c0 = 1 OR c1 = 2) THEN 1 ELSE 0 END), 0) FROM t0;
