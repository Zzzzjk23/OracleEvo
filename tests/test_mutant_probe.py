from phase2 import mutant_probe as mp
from phase2.mutant_probe import apply_site, find_sites, function_span, mask, sample_sites

SRC = '''
static int other(int a);
/* if (a==b) in a comment */
static int foo(
  int a,
  int b
){
  const char *z = "a==b && c";
  assert( a==0 );
  if( a==b && b<3 ){
    return b+1;
  }
#if 0
  return 0;
#endif
  return a>=2;
}
int bar(void){ return 7; }
'''


def test_function_span_finds_definition_not_prototype():
    m = mask(SRC)
    lo, hi = function_span(SRC, m, "foo")
    assert SRC[lo] == "{" and SRC[hi - 1] == "}"
    assert "return a>=2" in SRC[lo:hi] and "bar" not in SRC[lo:hi]
    assert function_span(SRC, m, "missing") is None


def test_sites_skip_strings_comments_asserts_and_preprocessor():
    m = mask(SRC)
    lo, hi = function_span(SRC, m, "foo")
    sites = find_sites(SRC, m, lo, hi, "foo")
    ops = sorted(s.op for s in sites)
    assert "eq->ne" in ops and "and->or" in ops and "lt->le" in ops and "ge->gt" in ops
    assert "negate-if" in ops
    assert all("assert" not in SRC[SRC.rfind("\n", 0, s.start):s.end] for s in sites)
    lines = {s.line for s in sites}
    assert SRC.split("\n")[7 - 1] not in lines  # 字符串所在行没有 == 以外的位置


def test_apply_site_changes_only_that_site():
    m = mask(SRC)
    lo, hi = function_span(SRC, m, "foo")
    site = next(s for s in find_sites(SRC, m, lo, hi) if s.op == "and->or")
    out = apply_site(SRC, site)
    assert out.count("||") == 1 and len(out) == len(SRC)
    assert SRC.count("&&") - out.count("&&") == 1


def test_sample_is_deterministic_and_covers_ops():
    m = mask(SRC)
    lo, hi = function_span(SRC, m, "foo")
    sites = find_sites(SRC, m, lo, hi)
    a = sample_sites(sites, 4, "s")
    assert a == sample_sites(sites, 4, "s")
    assert len({s.op for s in a}) == len(a)


def test_parse_edit_and_locate():
    from phase2.mutant_llm import locate, parse_edit
    reply = 'x\n```json\n{"old": "return a>=2;", "new": "return a>2;", "explanation": "e"}\n```'
    edit = parse_edit(reply)
    assert edit and edit["new"] == "return a>2;"
    assert parse_edit("no block") is None and parse_edit('```json\n{"old": 1}\n```') is None
    m = mask(SRC)
    lo, hi = function_span(SRC, m, "foo")
    start, end = locate(SRC, lo, hi, edit["old"], edit["new"])
    assert SRC[start:end] == "return a>=2;"
    assert isinstance(locate(SRC, lo, hi, "return ", "x"), str)       # 出现不止一次
    assert isinstance(locate(SRC, lo, hi, "same", "same"), str)        # 没有改动


def test_caught_names_skips_failed_queries_only():
    pairs = [("TLP", "a", "b"), ("NoREC", "c", "d"), ("EET", "e", "f"), ("CountWrap", "g", "h")]
    base = {"a": (1,), "b": (1,), "c": (2,), "d": (2,), "e": (3,), "f": (4,), "g": (5,), "h": (5,)}
    got = {"a": (1,), "b": (9,),          # 抓到
           "c": None, "d": (7,),          # 变异体上这条查询崩溃：这一对不算，但不影响别的对
           "e": (3,), "f": (5,),          # 基线上两边就不等：不算
           "g": (5,), "h": (5,)}          # 两边仍相等
    assert mp.caught_names(pairs, base, got) == {"TLP"}
