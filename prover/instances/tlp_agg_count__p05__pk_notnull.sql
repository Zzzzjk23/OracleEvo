-- instance: tlp_agg_count__p05__pk_notnull
-- family: TLP-AGG  template: tlp_agg_count  predicate: p05  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT COUNT(*) AS m FROM t0 WHERE NOT (c0 = 1 OR c1 = 2) UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE NOT (NOT (c0 = 1 OR c1 = 2)) UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE (NOT (c0 = 1 OR c1 = 2)) IS NULL) AS u;
