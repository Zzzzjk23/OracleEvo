CREATE VIRTUAL TABLE f USING fts5(x);
INSERT INTO f(f, rank) VALUES('pgsz', 32);
INSERT INTO f(f, rank) VALUES('secure-delete', 1)
;
WITH s(i) AS (
      VALUES(1) UNION ALL SELECT i+1 FROM s WHERE i<6
    )
    INSERT INTO f(rowid, x) 
    SELECT i, trim (
        replace(printf('%.40c', '.'), '.', iif(i<=4, 'cd ', 'zz '))
    ) FROM s;
DELETE FROM f WHERE rowid = 4;
SELECT rowid FROM f('cd')
;
SELECT rowid FROM f('zz')
;
SELECT rowid FROM f WHERE f MATCH 'cd' AND rowid>=5
;
