# SQLite 旧用例改写核对

采集命令 `docker exec oracleevo-dev python -m oracleevo.newbugs collect`。
按 `independent/candidates.jsonl` 的记录、文件和用例顺序，取 form 以 `do_test ` 开头的 2376 条记录。
用 `random.Random(20261220).sample(population, 10)` 无放回抽样，另核对全部 10 条多命令用例。
原文取自 `git -C third_party/sqlite show <commit>:<file>`。用 `tkinter.Tcl().splitlist` 拆分原文，和 `tcltest.extract_cases(normalize(raw))` 及候选记录比较名称、SQL、预期和前置命令顺序。SQL 和预期按提取器规则去除首尾空白。没有执行 Tcl 脚本或 SQL。

## 随机抽样

### old-0080 `where5-1.10`

`f07b484449103a4ba35d72434e0e0db939c6f2d8:test/where5.test` 第 82 行，核对相符。

原文

```tcl
do_test where5-1.10 {
  execsql {
    SELECT * FROM t1 WHERE x>NULL
  }
} {}
```

改写

```tcl
do_execsql_test where5-1.10 {
    SELECT * FROM t1 WHERE x>NULL
  } {}
```

### old-0151 `tkt3922.2`

`94c3a2b16f2bcd0b78a9a44d229145da8f172296:test/tkt3922.test` 第 24 行，核对相符。

原文

```tcl
do_test tkt3922.2 {
  execsql {
    DELETE FROM t1;
    INSERT INTO t1 VALUES('-9223372036854775809');
    SELECT a, typeof(a) FROM t1;
  }
} {-9.22337203685478e+18 real}
```

改写

```tcl
do_execsql_test tkt3922.2 {
    DELETE FROM t1;
    INSERT INTO t1 VALUES('-9223372036854775809');
    SELECT a, typeof(a) FROM t1;
  } {-9.22337203685478e+18 real}
```

### old-0080 `where5-3.8`

`f07b484449103a4ba35d72434e0e0db939c6f2d8:test/where5.test` 第 194 行，核对相符。

原文

```tcl
do_test where5-3.8 {
  execsql {
    SELECT * FROM t3 WHERE x=NULL
  }
} {}
```

改写

```tcl
do_execsql_test where5-3.8 {
    SELECT * FROM t3 WHERE x=NULL
  } {}
```

### old-0127 `boundary1-2.25.le.2`

`959403f8945a5b2a3c06b628600d052d5946e157:test/boundary1.test` 第 2937 行，核对相符。

原文

```tcl
do_test boundary1-2.25.le.2 {
  db eval {
    SELECT a FROM t1 WHERE rowid <= -3 ORDER BY a DESC
  }
} {64 63 58 55 54 53 52 47 44 37 32 29 21 11 2 1}
```

改写

```tcl
do_execsql_test boundary1-2.25.le.2 {
    SELECT a FROM t1 WHERE rowid <= -3 ORDER BY a DESC
  } {64 63 58 55 54 53 52 47 44 37 32 29 21 11 2 1}
```

### old-0127 `boundary1-2.43.3`

`959403f8945a5b2a3c06b628600d052d5946e157:test/boundary1.test` 第 4922 行，核对相符。

原文

```tcl
do_test boundary1-2.43.3 {
  db eval {
    SELECT rowid, x FROM t1 WHERE a=10
  }
} {281474976710655 0000ffffffffffff}
```

改写

```tcl
do_execsql_test boundary1-2.43.3 {
    SELECT rowid, x FROM t1 WHERE a=10
  } {281474976710655 0000ffffffffffff}
```

### old-0176 `tkt-f973c7ac3-1.$tn.3`

`6ac43394399ae3e19c60ca91719ada2fdc6af15b:test/tkt-f973c7ac31.test` 第 42 行，核对相符。

原文

```tcl
  do_test tkt-f973c7ac3-1.$tn.3 {
    execsql { 
      SELECT * FROM t WHERE c1 = 5 AND c2>0 AND c2<='5' ORDER BY c2 DESC 
    }
  } {5 5 5 4}
```

改写

```tcl
  do_execsql_test tkt-f973c7ac3-1.$tn.3 { 
      SELECT * FROM t WHERE c1 = 5 AND c2>0 AND c2<='5' ORDER BY c2 DESC 
    } {5 5 5 4}
```

### old-0127 `boundary1-2.26.ge.5`

`959403f8945a5b2a3c06b628600d052d5946e157:test/boundary1.test` 第 3017 行，核对相符。

原文

```tcl
do_test boundary1-2.26.ge.5 {
  db eval {
    SELECT a FROM t1 WHERE rowid >= 0 ORDER BY x
  }
} {59 60 41 5 31 4 49 30 61 8 16 23 50 48 62 15 42 18 24 9 6 12 40 20 51 14 36 39 22 46 35 57 19 7 56 25 34 10 26 13 43 27 45 17 28 3}
```

改写

```tcl
do_execsql_test boundary1-2.26.ge.5 {
    SELECT a FROM t1 WHERE rowid >= 0 ORDER BY x
  } {59 60 41 5 31 4 49 30 61 8 16 23 50 48 62 15 42 18 24 9 6 12 40 20 51 14 36 39 22 46 35 57 19 7 56 25 34 10 26 13 43 27 45 17 28 3}
```

### old-0127 `boundary1-2.14.ge.2`

`959403f8945a5b2a3c06b628600d052d5946e157:test/boundary1.test` 第 1637 行，核对相符。

原文

```tcl
do_test boundary1-2.14.ge.2 {
  db eval {
    SELECT a FROM t1 WHERE rowid >= -140737488355328 ORDER BY a DESC
  }
} {63 62 61 60 59 58 57 56 54 53 52 51 50 49 48 47 46 45 44 43 42 41 40 39 38 37 36 35 34 33 32 31 30 29 28 27 26 25 24 23 22 20 19 18 17 16 15 14 13 12 11 10 9 8 7 6 5 4 3 1}
```

改写

```tcl
do_execsql_test boundary1-2.14.ge.2 {
    SELECT a FROM t1 WHERE rowid >= -140737488355328 ORDER BY a DESC
  } {63 62 61 60 59 58 57 56 54 53 52 51 50 49 48 47 46 45 44 43 42 41 40 39 38 37 36 35 34 33 32 31 30 29 28 27 26 25 24 23 22 20 19 18 17 16 15 14 13 12 11 10 9 8 7 6 5 4 3 1}
```

### old-0185 `tkt-3998683a16.1`

`025586a259b68a5a81ad1114ec19881e996a2a54:test/tkt-3998683a16.test` 第 21 行，核对相符。

原文

```tcl
do_test tkt-3998683a16.1 {
  db eval {
    CREATE TABLE t1(x, y REAL);
    INSERT INTO t1 VALUES(1, '1.0');
    INSERT INTO t1 VALUES(2, '.125');
    INSERT INTO t1 VALUES(3, '123.');
    INSERT INTO t1 VALUES(4, '123.e+2');
    INSERT INTO t1 VALUES(5, '.125e+3');
    INSERT INTO t1 VALUES(6, '123e4');
    INSERT INTO t1 VALUES(11, '  1.0');
    INSERT INTO t1 VALUES(12, '  .125');
    INSERT INTO t1 VALUES(13, '  123.');
    INSERT INTO t1 VALUES(14, '  123.e+2');
    INSERT INTO t1 VALUES(15, '  .125e+3');
    INSERT INTO t1 VALUES(16, '  123e4');
    INSERT INTO t1 VALUES(21, '1.0  ');
    INSERT INTO t1 VALUES(22, '.125  ');
    INSERT INTO t1 VALUES(23, '123.  ');
    INSERT INTO t1 VALUES(24, '123.e+2  ');
    INSERT INTO t1 VALUES(25, '.125e+3  ');
    INSERT INTO t1 VALUES(26, '123e4  ');
    SELECT x FROM t1 WHERE typeof(y)=='real' ORDER BY x;
  }
} {1 2 3 4 5 6 11 12 13 14 15 16 21 22 23 24 25 26}
```

改写

```tcl
do_execsql_test tkt-3998683a16.1 {
    CREATE TABLE t1(x, y REAL);
    INSERT INTO t1 VALUES(1, '1.0');
    INSERT INTO t1 VALUES(2, '.125');
    INSERT INTO t1 VALUES(3, '123.');
    INSERT INTO t1 VALUES(4, '123.e+2');
    INSERT INTO t1 VALUES(5, '.125e+3');
    INSERT INTO t1 VALUES(6, '123e4');
    INSERT INTO t1 VALUES(11, '  1.0');
    INSERT INTO t1 VALUES(12, '  .125');
    INSERT INTO t1 VALUES(13, '  123.');
    INSERT INTO t1 VALUES(14, '  123.e+2');
    INSERT INTO t1 VALUES(15, '  .125e+3');
    INSERT INTO t1 VALUES(16, '  123e4');
    INSERT INTO t1 VALUES(21, '1.0  ');
    INSERT INTO t1 VALUES(22, '.125  ');
    INSERT INTO t1 VALUES(23, '123.  ');
    INSERT INTO t1 VALUES(24, '123.e+2  ');
    INSERT INTO t1 VALUES(25, '.125e+3  ');
    INSERT INTO t1 VALUES(26, '123e4  ');
    SELECT x FROM t1 WHERE typeof(y)=='real' ORDER BY x;
  } {1 2 3 4 5 6 11 12 13 14 15 16 21 22 23 24 25 26}
```

### old-0127 `boundary1-2.37.gt.2`

`959403f8945a5b2a3c06b628600d052d5946e157:test/boundary1.test` 第 4242 行，核对相符。

原文

```tcl
do_test boundary1-2.37.gt.2 {
  db eval {
    SELECT a FROM t1 WHERE rowid > -129 ORDER BY a DESC
  }
} {62 61 60 59 57 56 53 52 51 50 49 48 46 45 43 42 41 40 39 38 36 35 34 33 31 30 28 27 26 25 24 23 22 20 19 18 17 16 15 14 13 12 10 9 8 7 6 5 4 3}
```

改写

```tcl
do_execsql_test boundary1-2.37.gt.2 {
    SELECT a FROM t1 WHERE rowid > -129 ORDER BY a DESC
  } {62 61 60 59 57 56 53 52 51 50 49 48 46 45 43 42 41 40 39 38 36 35 34 33 31 30 28 27 26 25 24 23 22 20 19 18 17 16 15 14 13 12 10 9 8 7 6 5 4 3}
```

随机抽样相符 10/10。

## 全部多命令用例

### old-0040 `tkt1644-1.4`

`fd426c6611d9a0cea53a9d4a019b4e2875798994:test/tkt1644.test` 第 58 行，核对相符。

原文

```tcl
do_test tkt1644-1.4 {
  execsql {
    CREATE TEMP TABLE t1(x);
  }
  execsql {
    SELECT * FROM t1;
  }
} {}
```

改写

```tcl
execsql {
    CREATE TEMP TABLE t1(x);
  }
do_execsql_test tkt1644-1.4 {
    SELECT * FROM t1;
  } {}
```

### old-0064 `where4-5.1`

`72e8fa42f99399a1949d0d2967a0ac44dec6a52b:test/where4.test` 第 179 行，核对相符。

原文

```tcl
do_test where4-5.1 {
  execsql {
    CREATE TABLE t4(x,y,z,PRIMARY KEY(x,y));
  }
  execsql {
    SELECT *
      FROM t2 LEFT JOIN t4 b1
              LEFT JOIN t4 b2 ON b2.x=b1.x AND b2.y IN (b1.y);
  }
} {1 {} {} {} {} {} {} 2 {} {} {} {} {} {} 3 {} {} {} {} {} {}}
```

改写

```tcl
execsql {
    CREATE TABLE t4(x,y,z,PRIMARY KEY(x,y));
  }
do_execsql_test where4-5.1 {
    SELECT *
      FROM t2 LEFT JOIN t4 b1
              LEFT JOIN t4 b2 ON b2.x=b1.x AND b2.y IN (b1.y);
  } {1 {} {} {} {} {} {} 2 {} {} {} {} {} {} 3 {} {} {} {} {} {}}
```

### old-0064 `where4-6.1`

`72e8fa42f99399a1949d0d2967a0ac44dec6a52b:test/where4.test` 第 203 行，核对相符。

原文

```tcl
do_test where4-6.1 {
  execsql {
    CREATE TABLE t5(a,b,c,d,e,f,UNIQUE(a,b,c,d,e,f));
    INSERT INTO t5 VALUES(1,1,1,1,1,11111);
    INSERT INTO t5 VALUES(2,2,2,2,2,22222);
    INSERT INTO t5 VALUES(1,2,3,4,5,12345);
    INSERT INTO t5 VALUES(2,3,4,5,6,23456);
  }
  execsql {
    SELECT rowid FROM t5
     WHERE a IN (1,9,2) AND b=2 AND c IN (1,2,3,4) AND d>0
  }
} {3 2}
```

改写

```tcl
execsql {
    CREATE TABLE t5(a,b,c,d,e,f,UNIQUE(a,b,c,d,e,f));
    INSERT INTO t5 VALUES(1,1,1,1,1,11111);
    INSERT INTO t5 VALUES(2,2,2,2,2,22222);
    INSERT INTO t5 VALUES(1,2,3,4,5,12345);
    INSERT INTO t5 VALUES(2,3,4,5,6,23456);
  }
do_execsql_test where4-6.1 {
    SELECT rowid FROM t5
     WHERE a IN (1,9,2) AND b=2 AND c IN (1,2,3,4) AND d>0
  } {3 2}
```

### old-0064 `where4-7.1`

`72e8fa42f99399a1949d0d2967a0ac44dec6a52b:test/where4.test` 第 222 行，核对相符。

原文

```tcl
do_test where4-7.1 {
  execsql {
    CREATE TABLE t6(y,z,PRIMARY KEY(y,z));
  }
  execsql {
    SELECT * FROM t6 WHERE y=NULL AND z IN ('hello');
  }
} {}
```

改写

```tcl
execsql {
    CREATE TABLE t6(y,z,PRIMARY KEY(y,z));
  }
do_execsql_test where4-7.1 {
    SELECT * FROM t6 WHERE y=NULL AND z IN ('hello');
  } {}
```

### old-0070 `exclusive2-2.1`

`86a88114fa4a7c298836e4ef391416f9cf149f81:test/exclusive2.test` 第 135 行，核对相符。

原文

```tcl
do_test exclusive2-2.1 {
  execsql {PRAGMA locking_mode = exclusive;}
  execsql {
    BEGIN;
    DELETE FROM t1;
    INSERT INTO t1(a) VALUES(randstr(10, 400));
    INSERT INTO t1(a) VALUES(randstr(10, 400));
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    COMMIT;
    SELECT count(*) FROM t1;
  }
} {64}
```

改写

```tcl
execsql {PRAGMA locking_mode = exclusive;}
do_execsql_test exclusive2-2.1 {
    BEGIN;
    DELETE FROM t1;
    INSERT INTO t1(a) VALUES(randstr(10, 400));
    INSERT INTO t1(a) VALUES(randstr(10, 400));
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    INSERT INTO t1(a) SELECT randstr(10, 400) FROM t1;
    COMMIT;
    SELECT count(*) FROM t1;
  } {64}
```

### old-0079 `join5-2.1`

`0a168377ada98befc52a3dfedadc803804b50450:test/join5.test` 第 63 行，核对相符。

原文

```tcl
do_test join5-2.1 {
  execsql {
    CREATE TABLE ab(a,b);
    INSERT INTO "ab" VALUES(1,2);
    INSERT INTO "ab" VALUES(3,NULL);

    CREATE TABLE xy(x,y);
    INSERT INTO "xy" VALUES(2,3);
    INSERT INTO "xy" VALUES(NULL,1);
  }
  execsql {SELECT * FROM xy LEFT JOIN ab ON 0}
} {2 3 {} {} {} 1 {} {}}
```

改写

```tcl
execsql {
    CREATE TABLE ab(a,b);
    INSERT INTO "ab" VALUES(1,2);
    INSERT INTO "ab" VALUES(3,NULL);

    CREATE TABLE xy(x,y);
    INSERT INTO "xy" VALUES(2,3);
    INSERT INTO "xy" VALUES(NULL,1);
  }
do_execsql_test join5-2.1 {SELECT * FROM xy LEFT JOIN ab ON 0} {2 3 {} {} {} 1 {} {}}
```

### old-0080 `where5-1.0`

`f07b484449103a4ba35d72434e0e0db939c6f2d8:test/where5.test` 第 22 行，核对相符。

原文

```tcl
do_test where5-1.0 {
  execsql {
    CREATE TABLE t1(x TEXT);
    CREATE TABLE t2(x INTEGER);
    CREATE TABLE t3(x INTEGER PRIMARY KEY);
    INSERT INTO t1 VALUES(-1);
    INSERT INTO t1 VALUES(0);
    INSERT INTO t1 VALUES(1);
    INSERT INTO t2 SELECT * FROM t1;
    INSERT INTO t3 SELECT * FROM t2;
  }
  execsql {
    SELECT * FROM t1 WHERE x<0
  }
} {-1}
```

改写

```tcl
execsql {
    CREATE TABLE t1(x TEXT);
    CREATE TABLE t2(x INTEGER);
    CREATE TABLE t3(x INTEGER PRIMARY KEY);
    INSERT INTO t1 VALUES(-1);
    INSERT INTO t1 VALUES(0);
    INSERT INTO t1 VALUES(1);
    INSERT INTO t2 SELECT * FROM t1;
    INSERT INTO t3 SELECT * FROM t2;
  }
do_execsql_test where5-1.0 {
    SELECT * FROM t1 WHERE x<0
  } {-1}
```

### old-0131 `in4-3.3`

`25f42fe7a19ef79d1b2de97c0abd3a7df76798ef:test/in4.test` 第 125 行，核对相符。

原文

```tcl
do_test in4-3.3 {
  execsql {
    CREATE TABLE t3(x, y, z);
    CREATE INDEX t3i1 ON t3(x, y);
    INSERT INTO t3 VALUES(1, 1, 1);
    INSERT INTO t3 VALUES(10, 10, 10);
  }
  execsql { SELECT * FROM t3 WHERE x IN () }
} {}
```

改写

```tcl
execsql {
    CREATE TABLE t3(x, y, z);
    CREATE INDEX t3i1 ON t3(x, y);
    INSERT INTO t3 VALUES(1, 1, 1);
    INSERT INTO t3 VALUES(10, 10, 10);
  }
do_execsql_test in4-3.3 { SELECT * FROM t3 WHERE x IN () } {}
```

### old-0133 `alter4-1.2`

`bdb339ff7311068bc2d9d0a0a482e8fe2c2db14b:test/alter4.test` 第 62 行，核对相符。

原文

```tcl
do_test alter4-1.2 {
  execsql {ALTER TABLE abc ADD d INTEGER;}
  execsql {
    SELECT sql FROM sqlite_temp_master;
  }
} {{CREATE TABLE abc(a, b, c, d INTEGER)}}
```

改写

```tcl
execsql {ALTER TABLE abc ADD d INTEGER;}
do_execsql_test alter4-1.2 {
    SELECT sql FROM sqlite_temp_master;
  } {{CREATE TABLE abc(a, b, c, d INTEGER)}}
```

### old-0133 `alter4-1.3`

`bdb339ff7311068bc2d9d0a0a482e8fe2c2db14b:test/alter4.test` 第 68 行，核对相符。

原文

```tcl
do_test alter4-1.3 {
  execsql {ALTER TABLE abc ADD e}
  execsql {
    SELECT sql FROM sqlite_temp_master;
  }
} {{CREATE TABLE abc(a, b, c, d INTEGER, e)}}
```

改写

```tcl
execsql {ALTER TABLE abc ADD e}
do_execsql_test alter4-1.3 {
    SELECT sql FROM sqlite_temp_master;
  } {{CREATE TABLE abc(a, b, c, d INTEGER, e)}}
```

多命令用例相符 10/10。
