CREATE VIRTUAL TABLE t USING fts5(x);
INSERT INTO t(t, rank) VALUES('secure-delete', 1);
INSERT INTO t(t, rank) VALUES('pgsz', 64);
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<60)
    INSERT INTO t(rowid, x) SELECT i, printf('mysecq%03d', i) FROM n;
INSERT INTO t(rowid, x) VALUES(1000, 'mysecret');
INSERT INTO t(rowid, x) VALUES(1001, 'mysecretz');
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<60)
    INSERT INTO t(rowid, x) SELECT 2000+i, printf('zulu%03d', i) FROM n;
INSERT INTO t(t) VALUES('optimize');
SELECT CAST(term AS TEXT) FROM t_idx
   WHERE term >= CAST('0mysecr' AS BLOB) AND term < CAST('0mysecs' AS BLOB);
DELETE FROM t WHERE rowid = 1000;
SELECT CAST(term AS TEXT) FROM t_idx
   WHERE term >= CAST('0mysecr' AS BLOB) AND term < CAST('0mysecs' AS BLOB);
