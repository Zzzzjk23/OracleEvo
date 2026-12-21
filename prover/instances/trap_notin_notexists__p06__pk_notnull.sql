-- instance: trap_notin_notexists__p06__pk_notnull
-- family: TRAP  template: trap_notin_notexists  predicate: p06  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT * FROM t0 WHERE (c0 IN (1, 2, NULL)) AND c0 NOT IN (SELECT t1.c0 FROM t1);
-- q2
SELECT * FROM t0 WHERE (c0 IN (1, 2, NULL)) AND NOT EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0);
