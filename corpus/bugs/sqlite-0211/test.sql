SELECT (1, 2) IN ( (3, 4), (5, 6), (1, 3) );
SELECT (1, 2) IN ( (3, 4), (5, 6), (1, 2) );
SELECT (1, 2) IN ( (3, 2) );
SELECT (1, 2) IN ( (1, 2) );
SELECT (1, 2) IN ( );
SELECT (1, 2) NOT IN ( );
SELECT (400,400) IN ( [join $L ,] )
;
SELECT (1500,1500) IN ( [join $L ,] )
;
SELECT (1500,1499) IN ( [join $L ,] )
;
SELECT (1, 2) IN ( (1, 2), (3, 4, 5), (5, 6) )
;
SELECT (1, 2) IN ( (1, 2), 4, (5, 6) )
;
SELECT (1, 2, 3) IN ( (1, 2), (3, 4), (5, 6) )
;
SELECT 2 IN ( (1, 2), (3, 4), (5, 6) )
;
CREATE TABLE x2 (x, y);
INSERT INTO x2 VALUES (1234, 'abc');
CREATE TABLE x1 (a, b PRIMARY KEY COLLATE NOCASE) WITHOUT ROWID;
INSERT INTO x1 VALUES (1234, 'ABCD');
SELECT * FROM x2 CROSS JOIN x1 WHERE (1234, x2.y) > (x1.a, x1.b);
CREATE INDEX x1a ON x1(a);
SELECT * FROM x2 CROSS JOIN x1 WHERE (1234, x2.y) > (x1.a, x1.b);
CREATE TABLE t1 (a PRIMARY KEY, b COLLATE NOCASE) WITHOUT ROWID;
INSERT INTO t1 VALUES ('BBB', 'a');
SELECT * FROM t1 WHERE (t1.a, t1.b) <= ('BBB', 'CCC');
