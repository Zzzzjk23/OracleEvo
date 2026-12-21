# T2 构建结果

重算命令：`python -m oracleevo.newbugs build --out independent --workers 8 --force`。本文件由 `tools/build_candidates.py` 生成。

| 项目 | 数量 |
| --- | --- |
| 候选 | 323 |
| 两个版本都构建成功 | 290 |
| build_failed | 33 |
| 候选构建失败率 | 10.2%（风险线 20%，未超过） |
| 需要构建的不同版本（提交 + 编译选项） | 620 |
| 构建失败的版本 | 61 |
| 重试后才成功的版本 | 0 |
| 用了额外编译选项的候选 | 5 |
| 版本取法有备注的候选（多个修复提交、合并提交） | 0 |

## 按修复年份

| 年份 | 成功 | build_failed |
| --- | --- | --- |
| 2004 | 6 | 0 |
| 2005 | 28 | 0 |
| 2006 | 21 | 1 |
| 2007 | 36 | 1 |
| 2008 | 33 | 3 |
| 2009 | 25 | 14 |
| 2010 | 10 | 8 |
| 2011 | 10 | 2 |
| 2012 | 6 | 0 |
| 2013 | 13 | 3 |
| 2014 | 25 | 0 |
| 2015 | 12 | 0 |
| 2016 | 14 | 1 |
| 2017 | 28 | 0 |
| 2018 | 23 | 0 |

## 额外编译选项

| 选项 | 候选数 |
| --- | --- |
| SQLITE_ENABLE_RTREE | 3 |
| SQLITE_ENABLE_FTS4 | 1 |
| SQLITE_ENABLE_STAT3 | 1 |

## 构建失败

| 候选 | 版本 | 原因 |
| --- | --- | --- |
| old-0048 | buggy | configure/make failed for all variants; see build.log |
| old-0048 | fixed | configure/make failed for all variants; see build.log |
| old-0090 | buggy | requested flags not in compile_options: ['SQLITE_ENABLE_FTS4'] |
| old-0090 | fixed | requested flags not in compile_options: ['SQLITE_ENABLE_FTS4'] |
| old-0119 | buggy | requested flags not in compile_options: ['SQLITE_ENABLE_RTREE'] |
| old-0119 | fixed | requested flags not in compile_options: ['SQLITE_ENABLE_RTREE'] |
| old-0125 | buggy | configure/make failed for all variants; see build.log |
| old-0125 | fixed | configure/make failed for all variants; see build.log |
| old-0129 | buggy | configure/make failed for all variants; see build.log |
| old-0129 | fixed | configure/make failed for all variants; see build.log |
| old-0138 | fixed | configure/make failed for all variants; see build.log |
| old-0143 | buggy | configure/make failed for all variants; see build.log |
| old-0143 | fixed | configure/make failed for all variants; see build.log |
| old-0148 | buggy | configure/make failed for all variants; see build.log |
| old-0148 | fixed | configure/make failed for all variants; see build.log |
| old-0149 | buggy | configure/make failed for all variants; see build.log |
| old-0149 | fixed | configure/make failed for all variants; see build.log |
| old-0150 | buggy | configure/make failed for all variants; see build.log |
| old-0150 | fixed | configure/make failed for all variants; see build.log |
| old-0156 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0156 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0157 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0157 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0158 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0158 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0163 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0163 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0164 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0164 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0165 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0165 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0166 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0166 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0167 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0167 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0168 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0168 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0169 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0169 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0170 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0170 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0171 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0171 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0172 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0172 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0173 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0173 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0184 | buggy | configure/make failed for all variants; see build.log |
| old-0184 | fixed | configure/make failed for all variants; see build.log |
| old-0185 | buggy | configure/make failed for all variants; see build.log |
| old-0185 | fixed | configure/make failed for all variants; see build.log |
| old-0186 | buggy | configure/make failed for all variants; see build.log |
| old-0186 | fixed | configure/make failed for all variants; see build.log |
| old-0187 | buggy | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0188 | fixed | PermissionError: [Errno 13] Permission denied: './configure' |
| old-0212 | buggy | configure/make failed for all variants; see build.log |
| old-0212 | fixed | configure/make failed for all variants; see build.log |
| old-0213 | buggy | configure/make failed for all variants; see build.log |
| old-0213 | fixed | configure/make failed for all variants; see build.log |
| old-0214 | buggy | configure/make failed for all variants; see build.log |
| old-0214 | fixed | configure/make failed for all variants; see build.log |
| old-0268 | buggy | configure/make failed for all variants; see build.log |
| old-0268 | fixed | configure/make failed for all variants; see build.log |
