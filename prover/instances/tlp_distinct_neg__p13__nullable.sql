-- instance: tlp_distinct_neg__p13__nullable
-- family: TLP-DISTINCT  template: tlp_distinct_neg  predicate: p13  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT DISTINCT c0 FROM t0;
-- q2
SELECT c0 FROM t0 WHERE EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0) UNION ALL SELECT c0 FROM t0 WHERE NOT (EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0)) UNION ALL SELECT c0 FROM t0 WHERE (EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0)) IS NULL;
