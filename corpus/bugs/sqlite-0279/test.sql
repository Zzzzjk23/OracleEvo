CREATE TABLE o(a);
CREATE VIRTUAL TABLE r USING rtree(id, x1, x2);
INSERT INTO o(rowid) VALUES
    (0), (1), (6), (7), (10),
    (9223372036854775807), (-9223372036854775808);
INSERT INTO r SELECT rowid, 0, 1 FROM o;
CREATE VIRTUAL TABLE g USING geopoly();
INSERT INTO g(rowid, _shape)
      SELECT rowid, '[[0,0],[1,0],[0,1],[0,0]]' FROM o;
SELECT id FROM r WHERE id = $v
;
SELECT id FROM r WHERE rowid IN ($v, 7)
;
SELECT rowid FROM g WHERE rowid = $v
;
SELECT rowid FROM g WHERE rowid IN ($v, 7)
;
CREATE TABLE t1(x);
INSERT INTO t1 VALUES (6), (6.5), ('7abc'), ('1e1');
SELECT t1.x, g.rowid FROM t1 LEFT JOIN g ON g.rowid = t1.x;
DELETE FROM g WHERE rowid = 7.5;
UPDATE g SET rowid = 70 WHERE rowid = '7abc';
SELECT rowid FROM g WHERE rowid BETWEEN 0 AND 100;
