-- instance: constprop__p10__nullable
-- family: CONSTPROP  template: constprop  predicate: p10  schema: nullable  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (ABS(c0) > 1);
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (ABS(5) > 1);
