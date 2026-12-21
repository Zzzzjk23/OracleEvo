-- instance: eet_case_same__p11__nullable
-- family: EET  template: eet_case_same  predicate: p11  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT c1 AS r FROM t0;
-- q2
SELECT CASE WHEN COALESCE(c0, 0) = 0 THEN c1 ELSE c1 END AS r FROM t0;
