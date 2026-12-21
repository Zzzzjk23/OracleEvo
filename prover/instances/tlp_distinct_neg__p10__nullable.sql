-- instance: tlp_distinct_neg__p10__nullable
-- family: TLP-DISTINCT  template: tlp_distinct_neg  predicate: p10  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT DISTINCT c0 FROM t0;
-- q2
SELECT c0 FROM t0 WHERE ABS(c0) > 1 UNION ALL SELECT c0 FROM t0 WHERE NOT (ABS(c0) > 1) UNION ALL SELECT c0 FROM t0 WHERE (ABS(c0) > 1) IS NULL;
