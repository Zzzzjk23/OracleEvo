-- instance: eet_double_not__p08__nullable
-- family: EET  template: eet_double_not  predicate: p08  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c2 LIKE 'a%';
-- q2
SELECT * FROM t0 WHERE NOT (NOT (c2 LIKE 'a%'));
