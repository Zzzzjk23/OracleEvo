CREATE VIRTUAL TABLE t1 USING fts5(a, b, c, d, detail=%DETAIL%);
INSERT INTO t1 VALUES('a', 'b', 'c', 'd');
INSERT INTO t1 VALUES('d', 'a', 'b', 'c');
INSERT INTO t1 VALUES('c', 'd', 'a', 'b');
INSERT INTO t1 VALUES('b', 'c', 'd', 'a');
SELECT rowid FROM t1($q)
;
SELECT rowid FROM t1($q)
;
SELECT rowid FROM t1 WHERE $w
;
SELECT * FROM t1 WHERE rowid MATCH 'a'
;
SELECT fts5_expr('abcd AND cdef');
SELECT fts5_expr('{a b} : (abcd AND cdef)', 'a', 'b', 'c', 'd');
SELECT fts5_expr('-{c d} : (abcd AND cdef)', 'a', 'b', 'c', 'd');
CREATE VIRTUAL TABLE t3 USING fts5(c0);
INSERT INTO t3(rowid, c0) VALUES(1, 'x');
INSERT INTO t3(rowid, c0) VALUES(2, 'x b z');
SELECT rowid FROM t3 WHERE t3 MATCH 'z'
;
SELECT rowid FROM t3 WHERE t3 MATCH 'b OR -{c0} : x'
;
SELECT rowid FROM t3 WHERE t3 MATCH 'z NOT (b OR c0 : x)';
SELECT rowid FROM t3 WHERE t3 MATCH 'z NOT b';
SELECT rowid FROM t3 WHERE t3 MATCH 'z NOT (b OR -{c0} : q)';
SELECT rowid FROM t3 WHERE t3 MATCH 'z NOT (b OR -{c0} : x)';
