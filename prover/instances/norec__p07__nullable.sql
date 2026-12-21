-- instance: norec__p07__nullable
-- family: NoREC  template: norec  predicate: p07  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE c0 BETWEEN 1 AND 3;
-- q2
SELECT COALESCE(SUM(CASE WHEN c0 BETWEEN 1 AND 3 THEN 1 ELSE 0 END), 0) FROM t0;
