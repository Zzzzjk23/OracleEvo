-- instance: norec_neg__p03__nullable
-- family: NoREC  template: norec_neg  predicate: p03  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE c0 IS NULL;
-- q2
SELECT SUM(CASE WHEN c0 IS NULL THEN 1 ELSE 0 END) FROM t0;
