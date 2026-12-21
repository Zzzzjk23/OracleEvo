-- instance: constprop__p09__nullable
-- family: CONSTPROP  template: constprop  predicate: p09  schema: nullable  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (c0 + c1 > 2);
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (5 + c1 > 2);
