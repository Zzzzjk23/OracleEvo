-- instance: eet_double_not__p12__pk_notnull
-- family: EET  template: eet_double_not  predicate: p12  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2;
-- q2
SELECT * FROM t0 WHERE NOT (NOT (CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2));
