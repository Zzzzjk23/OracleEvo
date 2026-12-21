CREATE VIRTUAL TABLE t1 USING fts5(a, b);
INSERT INTO t1(rowid, a, b) VALUES (1, 'one', 'h e d c');
INSERT INTO t1(rowid, a, b) VALUES (2, 'r h c', 'p q s t u');
SELECT rowid, highlight(t1, 1, '[', ']') FROM t1('b : NEAR(h c, 2) OR r');
