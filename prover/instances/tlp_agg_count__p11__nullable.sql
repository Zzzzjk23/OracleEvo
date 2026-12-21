-- instance: tlp_agg_count__p11__nullable
-- family: TLP-AGG  template: tlp_agg_count  predicate: p11  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT COUNT(*) AS m FROM t0 WHERE COALESCE(c0, 0) = 0 UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE NOT (COALESCE(c0, 0) = 0) UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE (COALESCE(c0, 0) = 0) IS NULL) AS u;
