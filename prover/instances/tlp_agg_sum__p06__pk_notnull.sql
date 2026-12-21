-- instance: tlp_agg_sum__p06__pk_notnull
-- family: TLP-AGG  template: tlp_agg_sum  predicate: p06  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT SUM(c0) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT SUM(c0) AS m FROM t0 WHERE c0 IN (1, 2, NULL) UNION ALL SELECT SUM(c0) AS m FROM t0 WHERE NOT (c0 IN (1, 2, NULL)) UNION ALL SELECT SUM(c0) AS m FROM t0 WHERE (c0 IN (1, 2, NULL)) IS NULL) AS u;
