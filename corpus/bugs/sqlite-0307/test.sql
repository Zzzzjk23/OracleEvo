CREATE TABLE o(x);
INSERT INTO o VALUES(1),(2),(3);
CREATE TABLE t(i INT, b);
INSERT INTO t VALUES(1,1),(1,3);
CREATE INDEX p1 ON t(b) WHERE i=abs(-1);
SELECT o.x, t.b, t.i FROM o LEFT JOIN t NOT INDEXED
      ON t.i=abs(-1) AND t.b=o.x;
SELECT o.x, t.b, t.i FROM o LEFT JOIN t
      ON t.i=abs(-1) AND t.b=o.x;
