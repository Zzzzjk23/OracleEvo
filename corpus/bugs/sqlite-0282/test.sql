CREATE TABLE t1(a, b, c);
CREATE TABLE t2(c, d);
INSERT INTO t1 VALUES
      (1, 'a', 4), 
      (1, 'b', 3), 
      (1, 'c', 2), 
      (1, 'd', 1),
      (1, 'd', 2);
INSERT INTO t2 VALUES
      ('a', 4), 
      ('c', 1), 
      ('d', 1),
      ('d', 2);
CREATE INDEX t1abc ON t1(a, b, c);
ANALYZE;
UPDATE sqlite_stat1 SET stat = '2000 2 2 2' WHERE idx='t1abc';
ANALYZE sqlite_master;
DROP INDEX IF EXISTS t2idx;
$SQL
;
DROP TABLE t1;
CREATE TABLE t1(a, b, PRIMARY KEY(a, b)) WITHOUT ROWID;
INSERT INTO t1 VALUES(1, 1), (2, 1), (3, 1), (4, 1);
ANALYZE;
SELECT * FROM t1 WHERE a = 2 OR (a = 1 AND b IN (1, 2));
