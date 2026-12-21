-- instance: tlp_agg_avg_neg__p11__nullable
-- family: TLP-AGG  template: tlp_agg_avg_neg  predicate: p11  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT AVG(c0) FROM t0;
-- q2
SELECT AVG(u.m) FROM ( SELECT AVG(c0) AS m FROM t0 WHERE COALESCE(c0, 0) = 0 UNION ALL SELECT AVG(c0) AS m FROM t0 WHERE NOT (COALESCE(c0, 0) = 0) UNION ALL SELECT AVG(c0) AS m FROM t0 WHERE (COALESCE(c0, 0) = 0) IS NULL) AS u;
