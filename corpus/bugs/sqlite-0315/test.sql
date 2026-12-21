CREATE VIRTUAL TABLE t USING fts5(a);
INSERT INTO t(t, rank) VALUES('pgsz', 64);
INSERT INTO t(t, rank) VALUES('secure-delete', 1);
INSERT INTO t(rowid, a) VALUES(1, 'bbb');
WITH RECURSIVE s(i) AS (SELECT 10 UNION ALL SELECT i+1 FROM s WHERE i<200)
    INSERT INTO t(rowid, a) SELECT i, 'ccc' FROM s;
INSERT INTO t(rowid, a) VALUES(250, 'yyy zzz');
INSERT INTO t(rowid, a) VALUES(500, 'bbb zzz');
INSERT INTO t(t) VALUES('optimize');
SELECT rowid FROM t WHERE t MATCH 'bbb AND zzz';
DELETE FROM t WHERE rowid BETWEEN 10 AND 200;
SELECT rowid FROM t WHERE t MATCH 'bbb';
SELECT rowid FROM t WHERE t MATCH 'zzz';
SELECT rowid FROM t WHERE t MATCH 'bbb AND zzz';
