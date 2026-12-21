-- instance: tlp_distinct_neg__p15__nullable
-- family: TLP-DISTINCT  template: tlp_distinct_neg  predicate: p15  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT DISTINCT c0 FROM t0;
-- q2
SELECT c0 FROM t0 WHERE c0 IN (SELECT t1.c0 FROM t1) UNION ALL SELECT c0 FROM t0 WHERE NOT (c0 IN (SELECT t1.c0 FROM t1)) UNION ALL SELECT c0 FROM t0 WHERE (c0 IN (SELECT t1.c0 FROM t1)) IS NULL;
