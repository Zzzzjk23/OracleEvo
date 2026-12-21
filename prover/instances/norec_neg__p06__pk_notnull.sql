-- instance: norec_neg__p06__pk_notnull
-- family: NoREC  template: norec_neg  predicate: p06  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0 WHERE c0 IN (1, 2, NULL);
-- q2
SELECT SUM(CASE WHEN c0 IN (1, 2, NULL) THEN 1 ELSE 0 END) FROM t0;
