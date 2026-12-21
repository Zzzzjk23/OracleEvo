-- instance: tlp_agg_count__p11__pk_notnull
-- family: TLP-AGG  template: tlp_agg_count  predicate: p11  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT COUNT(*) AS m FROM t0 WHERE COALESCE(c0, 0) = 0 UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE NOT (COALESCE(c0, 0) = 0) UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE (COALESCE(c0, 0) = 0) IS NULL) AS u;
