-- instance: eet_double_not__p11__nullable
-- family: EET  template: eet_double_not  predicate: p11  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE COALESCE(c0, 0) = 0;
-- q2
SELECT * FROM t0 WHERE NOT (NOT (COALESCE(c0, 0) = 0));
