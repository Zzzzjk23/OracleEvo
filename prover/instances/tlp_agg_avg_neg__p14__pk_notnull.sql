-- instance: tlp_agg_avg_neg__p14__pk_notnull
-- family: TLP-AGG  template: tlp_agg_avg_neg  predicate: p14  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT AVG(c0) FROM t0;
-- q2
SELECT AVG(u.m) FROM ( SELECT AVG(c0) AS m FROM t0 WHERE c0 > (SELECT MIN(t1.c0) FROM t1) UNION ALL SELECT AVG(c0) AS m FROM t0 WHERE NOT (c0 > (SELECT MIN(t1.c0) FROM t1)) UNION ALL SELECT AVG(c0) AS m FROM t0 WHERE (c0 > (SELECT MIN(t1.c0) FROM t1)) IS NULL) AS u;
