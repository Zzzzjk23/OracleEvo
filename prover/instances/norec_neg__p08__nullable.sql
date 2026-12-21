-- instance: norec_neg__p08__nullable
-- family: NoREC  template: norec_neg  predicate: p08  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE c2 LIKE 'a%';
-- q2
SELECT SUM(CASE WHEN c2 LIKE 'a%' THEN 1 ELSE 0 END) FROM t0;
