PRAGMA page_size=65536;
CREATE TABLE t1(x);
SELECT unused>65000, pgsize FROM dbstat WHERE name='t1';
