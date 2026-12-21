-- instance: norec_neg__p08__pk_notnull
-- family: NoREC  template: norec_neg  predicate: p08  schema: pk_notnull  polarity: negative
CREATE TABLE t0 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
CREATE TABLE t1 (c0 INT NOT NULL, c1 INT NOT NULL, c2 VARCHAR(20) NOT NULL, PRIMARY KEY (c0));
-- q1
SELECT COUNT(*) FROM t0 WHERE c2 LIKE 'a%';
-- q2
SELECT SUM(CASE WHEN c2 LIKE 'a%' THEN 1 ELSE 0 END) FROM t0;
