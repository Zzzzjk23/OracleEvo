-- instance: tlp_agg_max__p03__pk_notnull
-- family: TLP-AGG  template: tlp_agg_max  predicate: p03  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT MAX(c0) FROM t0;
-- q2
SELECT MAX(u.m) FROM ( SELECT MAX(c0) AS m FROM t0 WHERE c0 IS NULL UNION ALL SELECT MAX(c0) AS m FROM t0 WHERE NOT (c0 IS NULL) UNION ALL SELECT MAX(c0) AS m FROM t0 WHERE (c0 IS NULL) IS NULL) AS u;
