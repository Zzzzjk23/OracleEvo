-- instance: tlp_where_neg__p12__pk_notnull
-- family: TLP-WHERE  template: tlp_where_neg  predicate: p12  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0;
-- q2
SELECT * FROM t0 WHERE CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2 UNION ALL SELECT * FROM t0 WHERE NOT (CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2);
