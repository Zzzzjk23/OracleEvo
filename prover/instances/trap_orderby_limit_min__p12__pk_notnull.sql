-- instance: trap_orderby_limit_min__p12__pk_notnull
-- family: TRAP  template: trap_orderby_limit_min  predicate: p12  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT c0 FROM t0 WHERE CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2 ORDER BY c0 LIMIT 1;
-- q2
SELECT MIN(c0) FROM t0 WHERE CASE WHEN c0 > 1 THEN c1 ELSE c0 END = 2;
