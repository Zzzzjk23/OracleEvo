-- instance: eet_double_not__p11__pk_notnull
-- family: EET  template: eet_double_not  predicate: p11  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE COALESCE(c0, 0) = 0;
-- q2
SELECT * FROM t0 WHERE NOT (NOT (COALESCE(c0, 0) = 0));
