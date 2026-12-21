from pathlib import Path

from phase3.report_page import cells, md_to_html, open_questions, section


def test_cells_keep_pipes_inside_code():
    assert cells("| a | `x|y` | **b** |") == ["a", "`x|y`", "**b**"]


def test_md_to_html_blocks_and_escaping(tmp_path):
    text = "# T\n\n一段 <b> **粗** `c<d`\n\n| h1 | h2 |\n| --- | --- |\n| 1 | `p|q` |\n\n- i\n- j\n\n```\nraw **x**\n```"
    out = md_to_html(text, tmp_path)
    assert "<h2>T</h2>" in out
    assert "一段 &lt;b&gt; <strong>粗</strong> <code>c&lt;d</code>" in out
    assert "<td><code>p|q</code></td>" in out and "<th>h1</th>" in out
    assert "<ul><li>i</li><li>j</li></ul>" in out
    assert "<pre><code>raw **x**</code></pre>" in out


def test_missing_figure_is_marked(tmp_path):
    assert "缺失：fig/a.svg" in md_to_html("![图](fig/a.svg)", tmp_path)


def test_section_and_questions(tmp_path):
    assert section("## A\nx\n## B\ny", "A") == "x"
    q = tmp_path / "q.md"
    q.write_text("| 2026-12-16 | 主题 | 问题？ | 待确认 |\n| 2026-12-16 | 旧 | 已答 | 已做 |\n", encoding="utf-8")
    assert open_questions(Path(q)) == [("主题", "问题？")]
