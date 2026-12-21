-- instance: constprop__p05__nullable
-- family: CONSTPROP  template: constprop  predicate: p05  schema: nullable  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (NOT (c0 = 1 OR c1 = 2));
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (NOT (5 = 1 OR c1 = 2));
