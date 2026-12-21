-- instance: trap_count_col__p11__nullable
-- family: TRAP  template: trap_count_col  predicate: p11  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT COUNT(c0) FROM t0 WHERE COALESCE(c0, 0) = 0;
-- q2
SELECT COUNT(*) FROM t0 WHERE COALESCE(c0, 0) = 0;
