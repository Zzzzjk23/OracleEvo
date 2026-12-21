-- instance: eet_case_true__p14__pk_notnull
-- family: EET  template: eet_case_true  predicate: p14  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT c1 AS r FROM t0 WHERE c0 > (SELECT MIN(t1.c0) FROM t1);
-- q2
SELECT CASE WHEN TRUE THEN c1 END AS r FROM t0 WHERE c0 > (SELECT MIN(t1.c0) FROM t1);
