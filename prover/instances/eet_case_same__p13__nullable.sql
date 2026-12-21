-- instance: eet_case_same__p13__nullable
-- family: EET  template: eet_case_same  predicate: p13  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT c1 AS r FROM t0;
-- q2
SELECT CASE WHEN EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0) THEN c1 ELSE c1 END AS r FROM t0;
