-- instance: constprop__p07__pk_notnull
-- family: CONSTPROP  template: constprop  predicate: p07  schema: pk_notnull  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (c0 BETWEEN 1 AND 3);
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (5 BETWEEN 1 AND 3);
