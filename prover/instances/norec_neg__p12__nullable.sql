-- instance: norec_neg__p12__nullable
-- family: NoREC  template: norec_neg  predicate: p12  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2;
-- q2
SELECT SUM(CASE WHEN CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2 THEN 1 ELSE 0 END) FROM t0;
