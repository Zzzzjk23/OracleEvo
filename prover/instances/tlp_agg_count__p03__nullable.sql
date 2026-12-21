-- instance: tlp_agg_count__p03__nullable
-- family: TLP-AGG  template: tlp_agg_count  predicate: p03  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(*) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT COUNT(*) AS m FROM t0 WHERE c0 IS NULL UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE NOT (c0 IS NULL) UNION ALL SELECT COUNT(*) AS m FROM t0 WHERE (c0 IS NULL) IS NULL) AS u;
