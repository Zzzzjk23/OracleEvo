-- instance: trap_count_col__p07__pk_notnull
-- family: TRAP  template: trap_count_col  predicate: p07  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(c0) FROM t0 WHERE c0 BETWEEN 1 AND 3;
-- q2
SELECT COUNT(*) FROM t0 WHERE c0 BETWEEN 1 AND 3;
