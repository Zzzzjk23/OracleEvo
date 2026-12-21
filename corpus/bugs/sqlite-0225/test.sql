CREATE TABLE t0(c0 INT, c1 TEXT, PRIMARY KEY(c0));
CREATE VIEW v74(vout) AS SELECT t0.c1 FROM t0 GROUP BY t0.c1;
INSERT INTO t0(c0, c1) VALUES (1, -89807229);
SELECT vout,
         (vout IN (SELECT t0.c1 FROM t0)) AS A,
         (vout IN (SELECT t0.c0 FROM t0)) AS D,
         ((vout IN (SELECT t0.c1 FROM t0)) AND NOT (vout IN (SELECT t0.c0 FROM t0))) AS P
           FROM v74;
SELECT * FROM v74
    WHERE (vout IN (SELECT t0.c1 FROM t0))
;
SELECT * FROM v74
    WHERE NOT (vout IN (SELECT t0.c0 FROM t0));
