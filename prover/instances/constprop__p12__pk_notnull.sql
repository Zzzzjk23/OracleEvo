-- instance: constprop__p12__pk_notnull
-- family: CONSTPROP  template: constprop  predicate: p12  schema: pk_notnull  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2);
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (CASE WHEN 5 > 1 THEN c1 ELSE 5 END = 2);
