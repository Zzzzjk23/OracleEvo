-- instance: eet_case_same__p05__pk_notnull
-- family: EET  template: eet_case_same  predicate: p05  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT c1 AS r FROM t0;
-- q2
SELECT CASE WHEN NOT (c0 = 1 OR c1 = 2) THEN c1 ELSE c1 END AS r FROM t0;
