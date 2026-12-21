-- instance: tlp_distinct_neg__p05__nullable
-- family: TLP-DISTINCT  template: tlp_distinct_neg  predicate: p05  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT DISTINCT c0 FROM t0;
-- q2
SELECT c0 FROM t0 WHERE NOT (c0 = 1 OR c1 = 2) UNION ALL SELECT c0 FROM t0 WHERE NOT (NOT (c0 = 1 OR c1 = 2)) UNION ALL SELECT c0 FROM t0 WHERE (NOT (c0 = 1 OR c1 = 2)) IS NULL;
