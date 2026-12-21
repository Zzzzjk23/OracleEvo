CREATE TABLE t1(x, y);
CREATE INDEX i1 ON t1( (addone(x)) );
CREATE INDEX i2 ON t1( ~(addone(x)) );
CREATE INDEX i2 ON t1( ~(addone(DISTINCT x)) );
DROP TABLE IF EXISTS t1;
CREATE TABLE t1(a INT, j TEXT);
INSERT INTO t1 VALUES(1,'{"x":[1,2]}');
SELECT json_array(json_extract(j,'$.x')) FROM t1 WHERE a=1;
SELECT json_array(+json_extract(j,'$.x')) FROM t1 WHERE a=1;
SELECT json_array(++json_extract(j,'$.x')) FROM t1 WHERE a=1;
CREATE INDEX ix ON t1(a, json_extract(j,'$.x'));
SELECT json_array(json_extract(j,'$.x')) FROM t1 WHERE a=1;
SELECT json_array(+json_extract(j,'$.x')) FROM t1 WHERE a=1;
SELECT json_array(++json_extract(j,'$.x')) FROM t1 WHERE a=1;
CREATE TABLE t3(a INT, b TEXT, c INT);
INSERT INTO t3 VALUES(0,'xyzzy', 1);
CREATE INDEX t3a ON t3(a+1);
SELECT * FROM (SELECT 99), t3 WHERE a=0 AND a+1=(SELECT 1);
DROP INDEX t3a;
CREATE INDEX t3ac ON t3(a+c);
SELECT * FROM (SELECT 99), t3 WHERE a=0 AND a+c=(SELECT 1);
SELECT * FROM (SELECT 99), t3 WHERE a=0 AND c=1 AND a+c=(SELECT 1);
CREATE TABLE t27l(id INTEGER PRIMARY KEY, k);
CREATE TABLE t27r(id INTEGER PRIMARY KEY, k, v);
INSERT INTO t27l VALUES(1,1),(2,2),(3,3),(4,NULL);
INSERT INTO t27r VALUES(1,1,'a'),(2,1,'b'),(3,3,NULL),(4,NULL,'d');
CREATE INDEX t27r1 ON t27r(k, coalesce(v,'zz'));
SELECT t27l.id, max(coalesce(v,'zz'))
    FROM t27l LEFT JOIN t27r NOT INDEXED ON t27r.k=t27l.k
   GROUP BY t27l.id;
SELECT t27l.id, max(coalesce(v,'zz'))
    FROM t27l LEFT JOIN t27r ON t27r.k=t27l.k
   GROUP BY t27l.id;
