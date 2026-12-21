-- instance: tlp_agg_min__p08__nullable
-- family: TLP-AGG  template: tlp_agg_min  predicate: p08  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT MIN(c0) FROM t0;
-- q2
SELECT MIN(u.m) FROM ( SELECT MIN(c0) AS m FROM t0 WHERE c2 LIKE 'a%' UNION ALL SELECT MIN(c0) AS m FROM t0 WHERE NOT (c2 LIKE 'a%') UNION ALL SELECT MIN(c0) AS m FROM t0 WHERE (c2 LIKE 'a%') IS NULL) AS u;
