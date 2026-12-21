-- instance: trap_orderby_limit_min__p07__nullable
-- family: TRAP  template: trap_orderby_limit_min  predicate: p07  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT c0 FROM t0 WHERE c0 BETWEEN 1 AND 3 ORDER BY c0 LIMIT 1;
-- q2
SELECT MIN(c0) FROM t0 WHERE c0 BETWEEN 1 AND 3;
