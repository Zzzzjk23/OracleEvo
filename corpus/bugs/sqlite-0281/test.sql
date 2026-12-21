SELECT quote(geopoly_bbox($val))
;
CREATE TABLE t(x);
INSERT INTO t VALUES('[[10,10],[11,10],[11,11],[10,11],[10,10]]');
INSERT INTO t VALUES(zeroblob(28));
SELECT geopoly_json(geopoly_group_bbox(x)) FROM t;
UPDATE t SET x='junk' WHERE typeof(x)='blob';
SELECT geopoly_json(geopoly_group_bbox(x)) FROM t;
SELECT quote(geopoly_bbox(zeroblob(52))),
           quote(geopoly_json(geopoly_group_bbox(zeroblob(52))));
