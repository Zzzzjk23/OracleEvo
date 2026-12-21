CREATE TABLE t(n INTEGER, parent INTEGER);
CREATE INDEX idx ON t(parent);
INSERT INTO t VALUES (1,  NULL);
INSERT INTO t VALUES (10, NULL);
SELECT count(*) FROM t b
    WHERE (b.parent IS NULL OR b.parent = 99)
    AND 5 <= +b.n
;
SELECT 'match' WHERE EXISTS (
      SELECT 1 FROM t b
      WHERE (b.parent IS NULL OR b.parent = 99)
      AND 5 <= +b.n
  )
;
