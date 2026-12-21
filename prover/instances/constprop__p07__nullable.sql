-- instance: constprop__p07__nullable
-- family: CONSTPROP  template: constprop  predicate: p07  schema: nullable  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (c0 BETWEEN 1 AND 3);
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (5 BETWEEN 1 AND 3);
