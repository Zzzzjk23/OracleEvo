-- instance: eet_double_not__p13__nullable
-- family: EET  template: eet_double_not  predicate: p13  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0);
-- q2
SELECT * FROM t0 WHERE NOT (NOT (EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0)));
