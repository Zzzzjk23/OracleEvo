-- instance: tlp_where__p09__pk_notnull
-- family: TLP-WHERE  template: tlp_where  predicate: p09  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0;
-- q2
SELECT * FROM t0 WHERE c0 + c1 > 2 UNION ALL SELECT * FROM t0 WHERE NOT (c0 + c1 > 2) UNION ALL SELECT * FROM t0 WHERE (c0 + c1 > 2) IS NULL;
