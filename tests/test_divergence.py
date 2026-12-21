from phase2 import divergence as dv

OBJDUMP = """
/tmp/a:     file format elf64-x86-64

Disassembly of section .text:

0000000000401106 <f>:
  401106:	push   %rbp
  401107:	mov    %rsp,%rbp
  401116:	call   40113f <__sanitizer_cov_trace_pc>
  40111b:	cmpl   $0x3,-0x14(%rbp)
  40111f:	jle    40112a <f+0x24>
  401121:	call   40113f <__sanitizer_cov_trace_pc>
  401126:	addl   $0x1,-0x14(%rbp)
  40112a:	call   40113f <__sanitizer_cov_trace_pc>
  40112f:	mov    -0x14(%rbp),%ebx
  40113e:	ret

000000000040113f <__sanitizer_cov_trace_pc>:
  40113f:	push   %rbp
  401143:	ret
""".splitlines()

LINES = """
Contents of the .debug_line section:

a.c:
File name                            Line number    Starting address    View    Stmt
sqlite3.c                                      1            0x401106               x
sqlite3.c                                      1            0x401116               x
sqlite3.c                                      2            0x401121               x
sqlite3.c                                      3            0x40112a               x
sqlite3.c                                      3            0x40112a       1       x
sqlite3.c                                      4            0x40112f               x
sqlite3.c                                      -            0x40113f
""".splitlines()


def test_parse_trace_calls_and_blocks():
    calls, funcs = dv.parse_trace_calls(OBJDUMP)
    assert calls == [(0x401116, 0x40111b), (0x401121, 0x401126), (0x40112a, 0x40112f)]
    assert funcs == [0x401106, 0x40113f]
    blocks = dv.make_blocks(calls, funcs)
    # 序言归第一个块；最后一个块到函数结尾
    assert blocks == [(0x401106, 0x401121, 0x40111b), (0x401121, 0x40112a, 0x401126), (0x40112a, 0x40113f, 0x40112f)]


def test_line_table_to_blocks():
    rows = dv.parse_line_table(LINES)
    assert rows[0] == (0x401106, 1) and rows[-1] == (0x40113f, None)
    ranges = dv.line_ranges(rows)
    # 长度为 0 的行（第 3 行第一次出现）至少占一个字节
    assert (0x40112a, 0x40112b, 3) in ranges
    blocks = dv.make_blocks(*dv.parse_trace_calls(OBJDUMP))
    lb = dv.line_blocks(ranges, blocks, {1, 2, 3, 4, 99})
    assert lb[1] == {0x40111b}
    assert lb[2] == {0x401126}
    assert lb[3] == {0x40112f}
    assert lb[4] == {0x40112f}
    assert 99 not in lb


def test_other_file_rows_end_ranges():
    rows = dv.parse_line_table(["shell.c   10   0x500000   x", "sqlite3.c  7  0x500010  x", "sqlite3.c  -  0x500020"])
    assert rows == [(0x500000, None), (0x500010, 7), (0x500020, None)]
    assert dv.line_ranges(rows) == [(0x500010, 0x500020, 7)]


def test_site_lines():
    src = "ab\ncd\nef\n"
    nl = dv.newline_offsets(src)
    assert dv.site_lines(nl, 0, 1) == [1]
    assert dv.site_lines(nl, 3, 5) == [2]
    assert dv.site_lines(nl, 1, 7) == [1, 2, 3]
    assert dv.site_lines(nl, 3, 3) == [2]     # 空区间按起点所在行


def test_classify():
    assert dv.classify((0, 0), (0, 0)) == "N"
    assert dv.classify((1, 0), (0, 0)) == "P"
    assert dv.classify((0, 0), (0, 2)) == "P"
    assert dv.classify((1, 2), (1, 2)) == "S"
    assert dv.classify((1, 2), (1, 3)) == "C"
    assert dv.classify((1, 0), (0, 1)) == "C"   # 两边都执行了，只是块不同


def test_segments_and_subtract():
    segs = dv.parse_segments("S 0 1:5 2:1\nS 1\nS 2 2:3\n")
    assert segs == [{1: 5, 2: 1}, {}, {2: 3}]
    v, neg = dv.subtract({1: 5, 2: 1}, {2: 1, 3: 1})
    assert v == {1: 5} and neg == 1


def rec(tier, n, defined, killed, mutant="m1"):
    return {"tier": tier, "n": n, "defined": defined, "killed": killed, "mutant": mutant}


def test_tier_table():
    t = dv.tier_table([rec("S", 3, 2, 1), rec("S", 1, 1, 0), rec("P", 2, 2, 2)])
    assert t["S"] == [4, 3, 1] and t["P"] == [2, 2, 2] and t["N"] == [0, 0, 0]


def test_necessity_thresholds():
    asym = [rec("C", 10, 10, 3, mutant=f"m{i}") for i in range(10)]          # 30 对、10 个变异体，全不对称
    r = dv.necessity(asym)
    assert r["killed_pairs"] == 30 and r["mutants"] == 10 and r["frac"] == 1.0 and r["verdict"] == "满足"
    r = dv.necessity(asym + [rec("S", 5, 5, 4, mutant="m0")])             # 30/34 < 90%
    assert r["verdict"] == "不满足"
    r = dv.necessity(asym[:9])                                               # 不够 10 个变异体
    assert r["verdict"] == "不能判定"
    r = dv.necessity(asym, frozenset({"P"}))                                 # 只把 P 算作不对称
    assert r["frac"] == 0.0


def test_gap_status_and_explained():
    assert dv.gap_status([]) == "no_sound"
    assert dv.gap_status([rec("N", 0, 0, 0)]) == "no_sound"
    assert dv.gap_status([rec("N", 3, 3, 0), rec("S", 2, 2, 0)]) == "sym_only"
    assert dv.gap_status([rec("S", 2, 2, 0), rec("C", 1, 1, 0)]) == "asym"
    assert dv.gap_status([rec("S", 2, 2, 0), rec("C", 1, 1, 0)], frozenset({"P"})) == "sym_only"
    r = dv.gap_explained({"a": "sym_only", "b": "asym", "c": "no_sound", "d": "sym_only"})
    assert r["eligible"] == 3 and r["sym_only"] == 2 and r["no_sound"] == 1 and r["verdict"] == "满足"
    r = dv.gap_explained({"a": "sym_only", "b": "asym", "c": "asym"})
    assert r["verdict"] == "不满足"


def test_mutation_class():
    assert dv.mutation_class("llm-free", "free", "  x = 1;") == "模型改写"
    assert dv.mutation_class("mech2", "and->or", "     && pTerm->eOperator==WO_EQ") == "机械：续行上的 &&/||"
    assert dv.mutation_class("mech", "negate-if", "  if( a>b ){") == "机械：整个 if 条件取反"
    assert dv.mutation_class("mech", "const+1", "  n = 3;") == "机械：其他（比较符、常量、单行内的逻辑运算）"
