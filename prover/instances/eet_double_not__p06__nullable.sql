-- instance: eet_double_not__p06__nullable
-- family: EET  template: eet_double_not  predicate: p06  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 IN (1, 2, NULL);
-- q2
SELECT * FROM t0 WHERE NOT (NOT (c0 IN (1, 2, NULL)));
