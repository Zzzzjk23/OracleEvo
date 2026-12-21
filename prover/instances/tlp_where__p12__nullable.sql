-- instance: tlp_where__p12__nullable
-- family: TLP-WHERE  template: tlp_where  predicate: p12  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0;
-- q2
SELECT * FROM t0 WHERE CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2 UNION ALL SELECT * FROM t0 WHERE NOT (CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2) UNION ALL SELECT * FROM t0 WHERE (CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2) IS NULL;
