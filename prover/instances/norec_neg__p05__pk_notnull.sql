-- instance: norec_neg__p05__pk_notnull
-- family: NoREC  template: norec_neg  predicate: p05  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0 WHERE NOT (c0 = 1 OR c1 = 2);
-- q2
SELECT SUM(CASE WHEN NOT (c0 = 1 OR c1 = 2) THEN 1 ELSE 0 END) FROM t0;
