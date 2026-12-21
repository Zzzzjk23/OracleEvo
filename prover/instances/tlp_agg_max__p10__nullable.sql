-- instance: tlp_agg_max__p10__nullable
-- family: TLP-AGG  template: tlp_agg_max  predicate: p10  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT MAX(c0) FROM t0;
-- q2
SELECT MAX(u.m) FROM ( SELECT MAX(c0) AS m FROM t0 WHERE ABS(c0) > 1 UNION ALL SELECT MAX(c0) AS m FROM t0 WHERE NOT (ABS(c0) > 1) UNION ALL SELECT MAX(c0) AS m FROM t0 WHERE (ABS(c0) > 1) IS NULL) AS u;
