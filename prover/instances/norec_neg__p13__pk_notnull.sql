-- instance: norec_neg__p13__pk_notnull
-- family: NoREC  template: norec_neg  predicate: p13  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0 WHERE EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0);
-- q2
SELECT SUM(CASE WHEN EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0) THEN 1 ELSE 0 END) FROM t0;
