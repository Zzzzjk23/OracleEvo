-- instance: tlp_agg_max__p04__nullable
-- family: TLP-AGG  template: tlp_agg_max  predicate: p04  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT MAX(c0) FROM t0;
-- q2
SELECT MAX(u.m) FROM ( SELECT MAX(c0) AS m FROM t0 WHERE c0 > 1 AND c1 < 3 UNION ALL SELECT MAX(c0) AS m FROM t0 WHERE NOT (c0 > 1 AND c1 < 3) UNION ALL SELECT MAX(c0) AS m FROM t0 WHERE (c0 > 1 AND c1 < 3) IS NULL) AS u;
