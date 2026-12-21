-- instance: eet_double_not__p10__nullable
-- family: EET  template: eet_double_not  predicate: p10  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE ABS(c0) > 1;
-- q2
SELECT * FROM t0 WHERE NOT (NOT (ABS(c0) > 1));
