-- instance: tlp_agg_count__p04__nullable
-- family: TLP-AGG  template: tlp_agg_count  predicate: p04  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT COUNT(*) AS m FROM t0 WHERE c0 > 1 AND c1 < 3 UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE NOT (c0 > 1 AND c1 < 3) UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE (c0 > 1 AND c1 < 3) IS NULL) AS u;
