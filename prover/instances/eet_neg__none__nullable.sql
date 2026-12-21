-- instance: eet_neg__none__nullable
-- family: EET  template: eet_neg  predicate: -  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = c0;
-- q2
SELECT * FROM t0;
