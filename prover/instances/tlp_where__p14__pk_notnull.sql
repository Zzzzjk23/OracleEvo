-- instance: tlp_where__p14__pk_notnull
-- family: TLP-WHERE  template: tlp_where  predicate: p14  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0;
-- q2
SELECT * FROM t0 WHERE c0 > (SELECT MIN(t1.c0) FROM t1) UNION ALL SELECT * FROM t0 WHERE NOT (c0 > (SELECT MIN(t1.c0) FROM t1)) UNION ALL SELECT * FROM t0 WHERE (c0 > (SELECT MIN(t1.c0) FROM t1)) IS NULL;
