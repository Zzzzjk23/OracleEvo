"""A small fixed bank of databases and queries where careless rewrites fail: NULL, empty, repeated rows, types, collation."""
from __future__ import annotations

BANK = [
    dict(name="nulls", setup=["CREATE TABLE t(x INTEGER, y TEXT);", "INSERT INTO t VALUES (1,'a'),(1,'a'),(0,'b'),(NULL,NULL);"],
         slots=[dict(cols="x", **{"from": "t"}, p="x=1"), dict(cols="*", **{"from": "t"}, p="x"), dict(cols="y, x", **{"from": "t"}, p="y > 'a' OR x IS NULL"),
                dict(cols="*", **{"from": "t"})]),
    dict(name="empty", setup=["CREATE TABLE t(x INTEGER, y TEXT);"],
         slots=[dict(cols="*", **{"from": "t"}, p="x=1"), dict(cols="x", **{"from": "t"})]),
    dict(name="repeats", setup=["CREATE TABLE t(x, y);", "INSERT INTO t VALUES (1,1),(1,1),(1,1),(2,'1'),(2,'1'),(1.0,1);"],
         slots=[dict(cols="x", **{"from": "t"}, p="x=1"), dict(cols="y", **{"from": "t"}, p="y=1"), dict(cols="*", **{"from": "t"}, p="typeof(y)='text'")]),
    dict(name="types", setup=["CREATE TABLE t(x NUMERIC, y TEXT, z);", "INSERT INTO t VALUES (1,'1',1),(1.5,'01','1'),('a','1.0',x'31'),(NULL,'',0),(9223372036854775807,'-1',-1);"],
         slots=[dict(cols="*", **{"from": "t"}, p="y=1"), dict(cols="z", **{"from": "t"}, p="z"), dict(cols="x, z", **{"from": "t"}, p="x > y"),
                dict(cols="*", **{"from": "t"}, p="z IN (1, 0)")]),
    dict(name="collation", setup=["CREATE TABLE t(x TEXT COLLATE NOCASE, y TEXT COLLATE RTRIM);", "INSERT INTO t VALUES ('a','b '),('A','b'),('B','B'),(NULL,' ');"],
         slots=[dict(cols="*", **{"from": "t"}, p="x='A'"), dict(cols="y", **{"from": "t"}, p="y='b'"), dict(cols="x", **{"from": "t"}, p="x BETWEEN 'a' AND 'B'")]),
    dict(name="join", setup=["CREATE TABLE t(x INTEGER, y TEXT);", "CREATE TABLE u(a INTEGER, b TEXT);", "INSERT INTO t VALUES (1,'a'),(2,'b'),(NULL,'c');",
                             "INSERT INTO u VALUES (1,'p'),(1,'q'),(NULL,'r');"],
         slots=[dict(cols="*", **{"from": "t LEFT JOIN u ON t.x = u.a"}, p="u.b IS NULL"), dict(cols="t.y, u.b", **{"from": "t JOIN u ON t.x = u.a"}, p="u.b > 'p'"),
                dict(cols="*", **{"from": "(SELECT x AS v FROM t) AS s"}, p="v"), dict(cols="t.x", **{"from": "t, u"}, p="t.x = u.a")]),
]
