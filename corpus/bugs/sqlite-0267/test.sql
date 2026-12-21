PRAGMA cache_size=10;
PRAGMA page_size=512;
CREATE TABLE t(x TEXT, pad TEXT);
WITH RECURSIVE c(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM c WHERE n<5000)
    INSERT INTO t SELECT printf('%*s', 8, ''), randomblob(2000) FROM c;
SELECT count(*) FROM (SELECT x FROM t ORDER BY x COLLATE decimal);
SELECT quote(decimal_add(NULL,1)), quote(decimal_add(1,NULL)),
         quote(decimal_add(NULL,NULL)),
         quote(decimal_sub(NULL,1)), quote(decimal_sub(1,NULL)),
         quote(decimal_sub(NULL,NULL)),
         quote(decimal_mul(NULL,2)), quote(decimal_mul(2,NULL));
CREATE TABLE t2(x,y);
INSERT INTO t2 VALUES(1,2),(NULL,3),(4,NULL),('1.5','2.25');
SELECT quote(decimal_add(x,y)), quote(decimal_sub(x,y)) FROM t2;
SELECT decimal_cmp('3e-1','0.5'), decimal_cmp('0e1','0.5'),
         decimal_cmp('0.000001e34','1e28'), decimal_cmp('0e-10','0'),
         decimal_cmp(decimal('3e-1'), decimal('0.5'));
