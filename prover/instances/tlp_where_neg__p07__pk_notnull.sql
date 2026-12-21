-- instance: tlp_where_neg__p07__pk_notnull
-- family: TLP-WHERE  template: tlp_where_neg  predicate: p07  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0;
-- q2
SELECT * FROM t0 WHERE c0 BETWEEN 1 AND 3 UNION ALL SELECT * FROM t0 WHERE NOT (c0 BETWEEN 1 AND 3);
