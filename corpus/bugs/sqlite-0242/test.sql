CREATE TABLE t1(c1 TEXT);
INSERT INTO t1 VALUES(0);
SELECT count(*) FROM t1
   WHERE (c1=json_quote(0)) AND (json_object('c',c1) IS '{"c":0}');
CREATE TABLE t2(c2 TEXT);
INSERT INTO t2 VALUES(0);
SELECT count(*) FROM t2
   WHERE (c2=json_quote(0)) AND (json_array(c2)<'[0]');
CREATE TABLE t0(c0 TEXT, c1 INT);
INSERT INTO t0 VALUES ('1', 10);
CREATE INDEX i0 ON t0(c1) WHERE c0=json_quote(1);
SELECT c0, (c0=json_quote(1) AND json_array(c0)='[1]') AS p FROM t0;
SELECT c0, json_quote(1), json_array(c0) FROM t0;
SELECT typeof(c0), typeof(json_quote(1)), typeof(json_array(c0)) FROM t0;
SELECT * FROM t0 NOT INDEXED 
  WHERE (c0=json_quote(1) AND json_array(c0)='[1]');
SELECT * FROM t0 WHERE (c0=json_quote(1) AND json_array(c0)='[1]');
