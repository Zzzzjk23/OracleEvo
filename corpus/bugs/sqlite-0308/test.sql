CREATE TABLE t1(t text, b blob)
;
DELETE FROM t1;
INSERT INTO t1(t) VALUES($string)
;
SELECT substr(t, $i1, $i2) FROM t1
;
SELECT substring($qstr, $i1, $i2)
;
SELECT hex(substr(b, $i1, $i2)) FROM t1
;
SELECT hex(substring(x'$hex', $i1, $i2))
;
SELECT ifnull(substr(NULL,1,1),'nil')
;
SELECT ifnull(substr(NULL,1),'nil')
;
SELECT ifnull(substr('abcdefg',NULL,1),'nil')
;
SELECT ifnull(substring('abcdefg',NULL),'nil')
;
SELECT ifnull(substr('abcdefg',1,NULL),'nil')
;
DELETE FROM t1;
INSERT INTO t1(t) VALUES($string)
;
SELECT substr(t, $idx) FROM t1
;
SELECT substring($qstr, $idx)
;
SELECT substr('abcdefghijklmnop',-1_000_000_000_000_000);
SELECT substr('abcdefghijklmnop',-1_000_000_000_000_000,
                                      999_999_999_999_995);
SELECT quote(substr(x'',2)), typeof(substr(x'',2));
