-- instance: norec__p08__nullable
-- family: NoREC  template: norec  predicate: p08  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0 WHERE c2 LIKE 'a%';
-- q2
SELECT COALESCE(SUM(CASE WHEN c2 LIKE 'a%' THEN 1 ELSE 0 END), 0) FROM t0;
