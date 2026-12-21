-- instance: tlp_agg_count__p08__pk_notnull
-- family: TLP-AGG  template: tlp_agg_count  predicate: p08  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT COUNT(*) AS m FROM t0 WHERE c2 LIKE 'a%' UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE NOT (c2 LIKE 'a%') UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE (c2 LIKE 'a%') IS NULL) AS u;
