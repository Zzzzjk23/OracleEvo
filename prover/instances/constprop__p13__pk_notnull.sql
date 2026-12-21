-- instance: constprop__p13__pk_notnull
-- family: CONSTPROP  template: constprop  predicate: p13  schema: pk_notnull  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0));
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = 5));
