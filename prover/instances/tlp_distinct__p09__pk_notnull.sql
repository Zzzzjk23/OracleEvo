-- instance: tlp_distinct__p09__pk_notnull
-- family: TLP-DISTINCT  template: tlp_distinct  predicate: p09  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT DISTINCT c0 FROM t0;
-- q2
SELECT DISTINCT u.c0 FROM ( SELECT c0 FROM t0 WHERE c0 + c1 > 2 UNION ALL SELECT c0 FROM t0 WHERE NOT (c0 + c1 > 2) UNION ALL SELECT c0 FROM t0 WHERE (c0 + c1 > 2) IS NULL) AS u;
