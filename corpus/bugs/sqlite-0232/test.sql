CREATE VIRTUAL TABLE t0 USING fts5(c0);
INSERT INTO t0(c0) VALUES ('0zero');
CREATE VIRTUAL TABLE t1 USING fts5vocab(t0, 'row');
SELECT term, term >= 5 FROM t1;
SELECT count(*) FROM t1 WHERE term >= 5;
