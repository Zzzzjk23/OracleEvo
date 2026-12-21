CREATE TABLE inv(sku TEXT PRIMARY KEY, qty INTEGER);
CREATE TABLE incoming(sku TEXT, qty INTEGER);
CREATE TRIGGER add_stock AFTER INSERT ON incoming BEGIN
    INSERT INTO inv(sku, qty) VALUES (new.sku, new.qty)
      ON CONFLICT(sku) DO UPDATE SET qty=qty+excluded.qty WHERE excluded.qty>0;
  END;
INSERT INTO inv VALUES('A',100),('B',7);
BEGIN;
INSERT INTO incoming VALUES ('A', 5);
SELECT sku, qty FROM inv;
ROLLBACK;
ALTER TABLE inv RENAME TO stock;
SELECT sql GLOB '*SET qty=qty+excluded.qty WHERE*'
    FROM sqlite_schema WHERE name = 'add_stock';
