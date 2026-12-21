WITH data(v) AS (
    SELECT value FROM generate_series(1,35,3)
    UNION ALL
    SELECT value FROM generate_series(10,30,4)
    UNION ALL
    SELECT value FROM generate_series(20,50,5)
    UNION ALL
    SELECT value FROM generate_series(30,60,6)
    UNION ALL
    SELECT value FROM generate_series(1,50,7)
    UNION ALL
    SELECT value FROM generate_series(10,80,8)
  )
  SELECT v FROM data ORDER BY v;
WITH data(v) AS (
    SELECT value FROM generate_series(1,35,3)
    UNION ALL
    SELECT value FROM generate_series(10,30,4)
    UNION ALL
    SELECT value FROM generate_series(20,50,5)
    UNION ALL
    SELECT value FROM generate_series(30,60,6)
    UNION ALL
    SELECT value FROM generate_series(1,50,7)
    UNION ALL
    SELECT value FROM generate_series(10,80,8)
  )
  SELECT v FROM data ORDER BY v;
CREATE TABLE t0(c0);
CREATE TABLE t1(c0 COLLATE RTRIM);
INSERT INTO t1 VALUES (''), (' ');
SELECT quote(x) FROM (
    SELECT c0 AS x FROM t0 UNION SELECT 1 UNION SELECT 2 UNION SELECT c0 FROM t1
  );
SELECT quote(c0) FROM (
    SELECT c0 FROM t0 UNION SELECT 1 UNION SELECT 2 UNION SELECT c0 FROM t1
    ORDER BY 1
  );
SELECT quote(x) FROM (
    SELECT 1 COLLATE BINARY AS x UNION SELECT 2 UNION SELECT ''
    UNION SELECT ' ' COLLATE RTRIM EXCEPT SELECT 9
  );
CREATE TABLE t2(c);
INSERT INTO t2 VALUES ('a'), ('A');
SELECT c || '' FROM t2 UNION SELECT 'b'
    UNION ALL SELECT 'x' COLLATE NOCASE ORDER BY 1;
SELECT 'a','b' UNION SELECT 'A','B'
    UNION ALL SELECT 'x' COLLATE NOCASE, 'y' COLLATE NOCASE ORDER BY 1;
SELECT quote(c0) FROM (
    SELECT c0 FROM t0 UNION SELECT 1 UNION SELECT 2 UNION SELECT c0 FROM t1
    ORDER BY 1
  );
SELECT 'a' UNION SELECT 'A' UNION ALL SELECT 'x' COLLATE NOCASE;
