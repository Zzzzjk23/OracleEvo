-- instance: tlp_where__p11__nullable
-- family: TLP-WHERE  template: tlp_where  predicate: p11  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0;
-- q2
SELECT * FROM t0 WHERE COALESCE(c0, 0) = 0 UNION ALL SELECT * FROM t0 WHERE NOT (COALESCE(c0, 0) = 0) UNION ALL SELECT * FROM t0 WHERE (COALESCE(c0, 0) = 0) IS NULL;
