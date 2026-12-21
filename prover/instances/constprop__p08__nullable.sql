-- instance: constprop__p08__nullable
-- family: CONSTPROP  template: constprop  predicate: p08  schema: nullable  polarity: positive  dialect_sensitive
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE c0 = 5 AND (c2 LIKE 'a%');
-- q2
SELECT * FROM t0 WHERE c0 = 5 AND (c2 LIKE 'a%');
