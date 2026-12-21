-- instance: tlp_distinct__p03__nullable
-- family: TLP-DISTINCT  template: tlp_distinct  predicate: p03  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT DISTINCT c0 FROM t0;
-- q2
SELECT DISTINCT u.c0 FROM ( SELECT c0 FROM t0 WHERE c0 IS NULL UNION ALL SELECT c0 FROM t0 WHERE NOT (c0 IS NULL) UNION ALL SELECT c0 FROM t0 WHERE (c0 IS NULL) IS NULL) AS u;
