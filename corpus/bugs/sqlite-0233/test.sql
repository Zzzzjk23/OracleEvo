CREATE VIRTUAL TABLE t0 USING fts5(c0, tokenize='trigram', detail=column);
CREATE VIRTUAL TABLE t1 USING fts5vocab(t0, 'instance');
INSERT INTO t0(c0) VALUES ('abc'), ('ABC');
SELECT (t0.c0 = t1.term) AND (t1.term COLLATE NOCASE = 'ABC') FROM t1, t0;
SELECT count(*) FROM t1, t0 
  WHERE (t0.c0 = t1.term) AND (t1.term COLLATE NOCASE = 'ABC');
