-- instance: trap_notin_notexists__p03__nullable
-- family: TRAP  template: trap_notin_notexists  predicate: p03  schema: nullable  polarity: negative
CREATE TABLE t0 (c0 INT, c1 INT, c2 VARCHAR(20));
CREATE TABLE t1 (c0 INT, c1 INT, c2 VARCHAR(20));
-- q1
SELECT * FROM t0 WHERE (c0 IS NULL) AND c0 NOT IN (SELECT t1.c0 FROM t1);
-- q2
SELECT * FROM t0 WHERE (c0 IS NULL) AND NOT EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0);
