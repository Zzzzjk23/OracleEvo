CREATE VIRTUAL TABLE t1 USING fts5(a, b UNINDEXED, tokenize=trigram);
INSERT INTO t1 VALUES('xyz', 'abcdef');
INSERT INTO t1 VALUES('abcdef', 'xyz');
CREATE VIRTUAL TABLE t2 USING fts5(
    a, b UNINDEXED, tokenize="trigram case_sensitive 1"
  );
INSERT INTO t2 SELECT a, b FROM t1;
SELECT rowid FROM t1 WHERE b LIKE '%bcd%';
