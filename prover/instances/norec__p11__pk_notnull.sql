-- instance: norec__p11__pk_notnull
-- family: NoREC  template: norec  predicate: p11  schema: pk_notnull  polarity: positive
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0 WHERE COALESCE(c0, 0) = 0;
-- q2
SELECT COALESCE(SUM(CASE WHEN COALESCE(c0, 0) = 0 THEN 1 ELSE 0 END), 0) FROM t0;
