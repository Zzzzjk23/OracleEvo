-- instance: constprop__p11__nullable
-- family: CONSTPROP  template: constprop  predicate: p11  schema: nullable  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (COALESCE(c0, 0) = 0);
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (COALESCE(5, 0) = 0);
