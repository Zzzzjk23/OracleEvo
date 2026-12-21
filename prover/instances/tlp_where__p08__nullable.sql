-- instance: tlp_where__p08__nullable
-- family: TLP-WHERE  template: tlp_where  predicate: p08  schema: nullable  polarity: positive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0;
-- q2
SELECT * FROM t0 WHERE c2 LIKE 'a%' UNION ALL SELECT * FROM t0 WHERE NOT (c2 LIKE 'a%') UNION ALL SELECT * FROM t0 WHERE (c2 LIKE 'a%') IS NULL;
