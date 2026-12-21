PRAGMA encoding='UTF-16le';
CREATE TABLE t1(x TEXT);
INSERT INTO t1 VALUES('1.5'||char(0x20AC)),('2e3'||char(0x20AC)),
                       ('12'||char(0x20AC)),('1.5x'),('1.5'||char(0xe9));
SELECT CAST(x AS NUMERIC), typeof(CAST(x AS NUMERIC)), x+0, CAST(x AS REAL)
    FROM t1;
