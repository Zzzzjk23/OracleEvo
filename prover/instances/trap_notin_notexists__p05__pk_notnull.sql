-- instance: trap_notin_notexists__p05__pk_notnull
-- family: TRAP  template: trap_notin_notexists  predicate: p05  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE (NOT (c0 = 1 OR c1 = 2)) AND c0 NOT IN (SELECT t1.c0 FROM t1);
-- q2
SELECT * FROM t0 WHERE (NOT (c0 = 1 OR c1 = 2)) AND NOT EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0);
