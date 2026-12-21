CREATE VIRTUAL TABLE ft USING fts5(
      a, b UNINDEXED, content='', contentless_unindexed=1
  );
INSERT INTO ft(rowid, a, b) VALUES (1, 'x y', 'b1');
SELECT name FROM sqlite_schema ORDER BY name;
ALTER TABLE ft RENAME TO ft2;
SELECT name FROM sqlite_schema ORDER BY name;
