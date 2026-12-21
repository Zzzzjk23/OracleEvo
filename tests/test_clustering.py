import numpy as np

from phase1 import clustering as c
from phase1.cfunctions import functions

SOURCE = """\
#include <x.h>
static const int a[] = {
  1, 2,
};
/* int commented(void){
}
*/
static int first(
  int x,       /* ( */
  char *z
){
  if( x ){
    return '}';
  }
  return 0;
}
struct S {
  int y;
};
int oneLine(void){ return 1; }
#ifdef Z
SQLITE_PRIVATE void *second(void)
{
  return "{";
}
#endif
"""


def test_functions_finds_definitions_only():
    assert [(n, s, e) for n, s, e in functions(SOURCE)] == [
        ("first", 8, 16), ("oneLine", 20, 20), ("second", 22, 25)]


def test_old_ranges_and_touched():
    diff = "@@ -10 +10,2 @@\n@@ -16,0 +17,3 @@\n@@ -23,2 +27 @@\n"
    assert c.old_ranges(diff) == [(10, 10), (16, 16), (23, 24)]
    funcs = [("first", 8, 16), ("second", 22, 25)]
    assert c.touched(funcs, [(10, 11)]) == ["first"]
    assert c.touched(funcs, [(23, 24)]) == ["second"]
    assert c.touched(funcs, [(18, 19)]) == []


def test_insertion_after_closing_brace_is_not_attributed():
    funcs = [("first", 8, 16)]
    assert c.touched(funcs, c.old_ranges("@@ -16,0 +17,3 @@")) == []
    assert c.touched(funcs, c.old_ranges("@@ -12,0 +13 @@")) == ["first"]


def test_weights_split_each_bug_evenly():
    w = c.weights([["a"], ["a", "b"]])
    assert w["a"] == 1.5 and w["b"] == 0.5


def test_simulate_draws_distinct_units_per_bug():
    p = np.array([0.98, 0.01, 0.01])
    shares, hit = c.simulate([3, 3], p, 1, 20, np.random.default_rng(0))
    assert np.allclose(hit, 3)          # 每个 bug 必须抽到 3 个不同单位
    assert np.allclose(shares, 1 / 3)


def test_concentrated_data_passes_and_uniform_data_does_not():
    sizes = {f"f{i}": 10 for i in range(200)}
    concentrated = [["f0"]] * 40 + [[f"f{i}"] for i in range(1, 41)]
    spread = [[f"f{i}"] for i in range(80)]
    assert c.passes(c.analyse(concentrated, sizes, 5, 300, uniform=False))
    assert not c.passes(c.analyse(spread, sizes, 5, 300, uniform=False))
