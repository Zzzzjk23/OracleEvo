-- instance: eet_double_not__p12__nullable
-- family: EET  template: eet_double_not  predicate: p12  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2;
-- q2
SELECT * FROM t0 WHERE NOT (NOT (CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2));
