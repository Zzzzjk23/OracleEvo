CREATE TABLE t0(c0 INT, c1 INT, "true" INT);
INSERT INTO t0 VALUES(0, 0, 99), (1, 1, 99);
SELECT count(*) FROM t0 WHERE (c0, c1) IN (VALUES(0, 2), (1, 0.5 IS true));
SELECT count(*) FROM t0 WHERE (c0, c1) IN (VALUES(1, 0.5 IS true), (0, 2));
