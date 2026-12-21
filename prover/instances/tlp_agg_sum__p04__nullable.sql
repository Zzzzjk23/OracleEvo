-- instance: tlp_agg_sum__p04__nullable
-- family: TLP-AGG  template: tlp_agg_sum  predicate: p04  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT SUM(c0) FROM t0;
-- q2
SELECT SUM(u.m) FROM ( SELECT SUM(c0) AS m FROM t0 WHERE c0 > 1 AND c1 < 3 UNION ALL SELECT SUM(c0) AS m FROM t0 WHERE NOT (c0 > 1 AND c1 < 3) UNION ALL SELECT SUM(c0) AS m FROM t0 WHERE (c0 > 1 AND c1 < 3) IS NULL) AS u;
