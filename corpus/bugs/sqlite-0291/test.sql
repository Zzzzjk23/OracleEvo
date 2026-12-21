CREATE TABLE t1(c INTEGER PRIMARY KEY, d, CHECK(rowid>0));
CREATE VIEW v1 AS SELECT rowid, oid, c FROM t1;
CREATE TRIGGER tr1 AFTER INSERT ON t1 BEGIN
    SELECT new.rowid, new.c;
    UPDATE t1 SET d=rowid WHERE _rowid_=new.c;
  END;
ALTER TABLE t1 RENAME COLUMN c TO z;
SELECT sql FROM sqlite_schema;
