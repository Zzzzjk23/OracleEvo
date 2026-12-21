-- instance: constprop__p06__pk_notnull
-- family: CONSTPROP  template: constprop  predicate: p06  schema: pk_notnull  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (c0 IN (1, 2, NULL));
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (5 IN (1, 2, NULL));
