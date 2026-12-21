CREATE VIRTUAL TABLE t3 USING fts5(x);
INSERT INTO t3 VALUES('a b c'), ('d e f'), ('g h i');
SELECT count(*) FROM t3_data;
BEGIN;
INSERT INTO t3(t3, rank) VALUES('secure-delete', 1);
ROLLBACK;
SELECT * FROM t3_config;
DELETE FROM t3 WHERE rowid=2;
SELECT count(*) FROM t3_data;
