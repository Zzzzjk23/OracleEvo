-- instance: eet_double_not__p14__nullable
-- family: EET  template: eet_double_not  predicate: p14  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 > (SELECT MIN(t1.c0) FROM t1);
-- q2
SELECT * FROM t0 WHERE NOT (NOT (c0 > (SELECT MIN(t1.c0) FROM t1)));
