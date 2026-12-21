-- instance: norec_neg__p13__nullable
-- family: NoREC  template: norec_neg  predicate: p13  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0);
-- q2
SELECT SUM(CASE WHEN EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0) THEN 1 ELSE 0 END) FROM t0;
