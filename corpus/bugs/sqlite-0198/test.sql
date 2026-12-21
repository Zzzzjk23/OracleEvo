CREATE TABLE items (
    Id INTEGER  /* rowid alias */,
    Item INTEGER  /* any type */,
    Test TEXT  /* TEXT or BLOB */,
    Filler,  /* any type */
    PRIMARY KEY(Id),
    UNIQUE(Item, Id)
  );
INSERT INTO items (Id, Item)
    VALUES (1, 2), (2, 2), (3, 3), (4, 5);
UPDATE items SET test='ok'
    WHERE (Id, Item) IN (SELECT Id, Item FROM items);
SELECT Id, Item, test FROM items ORDER BY id;
CREATE TABLE t1(a INTEGER PRIMARY KEY, b, c, d);
CREATE INDEX idx ON t1(b,a);
INSERT INTO t1(a,b) VALUES (1, 22);
SELECT * FROM t1 INDEXED BY idx WHERE (b,a) IN (SELECT b,a FROM t1);
DROP TABLE t1;
CREATE TABLE t1(a, b, c, d);
CREATE INDEX idx ON t1(b,a,a);
INSERT INTO t1(a,b) VALUES (1, 22);
SELECT * FROM t1 INDEXED BY idx WHERE (b,a) IN (SELECT b,a FROM t1);
DROP TABLE t1;
CREATE TABLE t1(id INTEGER PRIMARY KEY, a INT);
CREATE INDEX t1a ON t1(a,id);
CREATE TABLE t2(id INTEGER PRIMARY KEY);
WITH RECURSIVE c(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM c WHERE n<100)
    INSERT INTO t1(id,a) SELECT n, 777 FROM c;
INSERT INTO t2 SELECT id FROM t1;
SELECT *
    FROM t1 JOIN t2 USING(id)
   WHERE t1.a=777 AND t2.id>999
   ORDER BY t1.id;
EXPLAIN QUERY PLAN
  SELECT *
    FROM t1 JOIN t2 USING(id)
   WHERE t1.a=777 AND t2.id>999
   ORDER BY t1.id;
DROP TABLE IF EXISTS t1;
CREATE TABLE t1(c1 TEXT, c2 INTEGER, PRIMARY KEY(c1, c2));
INSERT INTO t1(c1, c2) VALUES ('a', 1);
SELECT ('a', 1) IN (SELECT c1, c2 from t1);
SELECT (1, 'a') IN (SELECT c2, c1 from t1);
