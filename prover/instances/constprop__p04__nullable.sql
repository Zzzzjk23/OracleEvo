-- instance: constprop__p04__nullable
-- family: CONSTPROP  template: constprop  predicate: p04  schema: nullable  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (c0 > 1 AND c1 < 3);
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (5 > 1 AND c1 < 3);
