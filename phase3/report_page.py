"""Build one self-contained HTML page from the Phase 3 reports and result files.

Reads reports/phase3/*.md (made by phase3/report.py), the figures in reports/phase3/fig/, the summaries in
phase3/results/v1/ and the 2026-12-16 rows of logs/open_questions.md. Computes nothing new: every number on
the page is copied from those files.

    python phase3/report_page.py                 # writes reports/phase3/index.html
    python phase3/report_page.py --out page.html
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase3 import common  # noqa: E402
from phase3.report import LABEL_ZH, SUPPORT_LABELS  # noqa: E402

VIEWS = (  # (hash, nav label, report file)
    ("summary", "总表", "summary.md"),
    ("data", "3.0 数据", "3.0_data.md"),
    ("complementarity", "3.1 组合", "3.1_complementarity.md"),
    ("conditional", "3.2 场景", "3.2_conditional.md"),
    ("divergence", "3.3 分歧", "3.3_divergence.md"),
    ("failure", "3.4 漏检", "3.4_failure.md"),
)
esc = html.escape


# ---------- Markdown subset -> HTML ----------

def inline(text: str) -> str:
    out = []
    for i, part in enumerate(re.split(r"(`[^`]*`)", text)):
        if i % 2:
            out.append(f"<code>{esc(part[1:-1])}</code>")
            continue
        part = esc(part, quote=False)
        part = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", part)
        part = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', part)
        out.append(part)
    return "".join(out)


def cells(line: str) -> list[str]:
    """Split a pipe-table row; pipes inside code spans stay in the cell."""
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    parts, cur, code = [], [], False
    for ch in body:
        if ch == "`":
            code = not code
        if ch == "|" and not code:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur).strip())
    return parts


def figure(alt: str, src: str, base: Path) -> str:
    path = (base / src).resolve()
    if path.suffix != ".svg" or not path.is_file():
        return f"<p>{esc(alt)}（缺失：{esc(src)}）</p>"
    svg = re.sub(r"<\?xml[^>]*>\s*", "", path.read_text(encoding="utf-8"))
    return f'<figure><div class="scroll fig">{svg}</div><figcaption>{esc(alt)}</figcaption></figure>'


def md_to_html(text: str, base: Path, shift: int = 1) -> str:
    lines, out, i = text.split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if not s:
            i += 1
        elif s.startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("```"):
                j += 1
            out.append("<pre><code>" + esc("\n".join(lines[i + 1:j])) + "</code></pre>")
            i = j + 1
        elif m := re.match(r"(#{1,6})\s+(.*)", s):
            level = min(len(m.group(1)) + shift, 6)
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
            i += 1
        elif m := re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", s):
            out.append(figure(m.group(1), m.group(2), base))
            i += 1
        elif s.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            head, body = rows[0], [r for r in rows[1:] if not all(re.fullmatch(r":?-{3,}:?", c) for c in r)]
            th = "".join(f"<th>{inline(c)}</th>" for c in head)
            tb = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
            out.append(f'<div class="scroll"><table><thead><tr>{th}</tr></thead><tbody>{tb}</tbody></table></div>')
        elif re.match(r"(-|\d+\.) ", s):
            ordered = s[0].isdigit()
            items = []
            while i < len(lines) and re.match(r"(-|\d+\.) ", lines[i].strip()):
                items.append(re.sub(r"^(-|\d+\.) ", "", lines[i].strip()))
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in items) + f"</{tag}>")
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(r"(#{1,6}\s|\||```|(-|\d+\.) |!\[)", lines[i].strip()):
                para.append(lines[i].strip())
                i += 1
            out.append(f"<p>{inline(' '.join(para))}</p>")
    return "\n".join(out)


def section(text: str, heading: str) -> str:
    """Body of one '## heading' section of a markdown report, without the heading."""
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.S | re.M)
    return m.group(1).strip() if m else ""


# ---------- Overview numbers (copied from result files) ----------

def load(name):
    path = common.RESULTS / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def zh(label) -> str:
    return LABEL_ZH.get(label, label) if label else "缺失"


def overview_rows() -> list[dict]:
    cfg = load("config.json")["delta"]
    s31, s32, s33, s34 = (load(f"3{k}_summary.json") for k in (1, 2, 3, 4))
    t32, t33, t34 = (load(f"3{k}_summary_stable.json") for k in (2, 3, 4))
    rows = []
    p = s31["primary"]
    rows.append(dict(id="3.1", view="complementarity", q="考虑已覆盖对象的组合，能否在未参与排序的函数上多覆盖缺口",
                     metric="Coverage@5(Greedy) − Coverage@5(Top)", point=p["delta"], lo=p["ci_low"], hi=p["ci_high"],
                     delta=cfg["31_coverage"], label=p["verdict"], stable="不适用",
                     note=f"Greedy {p['numerator_greedy']} / Top {p['numerator_top']}，分母 {p['denominator']}"))
    p = s32["primary"]
    rows.append(dict(id="3.2", view="conditional", q="按场景选 oracle，能否比全局选一个多命中",
                     metric="每千次检查多出的命中", point=p["delta"], lo=p["lo"], hi=p["hi"], delta=cfg["32_hits_per_1000"],
                     label=zh(p["label"]), stable=zh(t32["primary"]["label"]) if t32 else "缺失",
                     note=(f"每千次命中：条件 {p['conditional_per_1000']:.1f}，全局 {p['global_per_1000']:.1f}，"
                           f"均匀随机 {p['uniform_per_1000']:.1f}，上界 {p['upper_per_1000']:.1f}")))
    m = s33["runs"]["H"]["function"]["main"]
    c = m["comparisons"]
    st = t33["runs"]["H"]["function"]["main"]["verdict"]["label"] if t33 else None
    rows.append(dict(id="3.3", view="divergence", q="已知两边走法不同，能否额外解释命中",
                     metric="1 − LL(D)/LL(C)", point=c["C->D"]["relative"], lo=c["C->D"]["lo"], hi=c["C->D"]["hi"],
                     delta=cfg["33_relative_ll"], label=zh(m["verdict"]["label"]), stable=zh(st),
                     note=(f"绝对分解：可达性 {c['C->Reach']['absolute']:.4f}，不对称 {c['Reach->Asym']['absolute']:.4f}，"
                           f"单侧/双侧 {c['Asym->D']['absolute']:.4f}")))
    p = s34["H"]["function"]["primary"]
    st = t34["H"]["function"]["primary"]["verdict"]["label"] if t34 else None
    rows.append(dict(id="3.4", view="failure", q="oracle 与场景的交互，能否解释漏检中的 F2",
                     metric="1 − LL(F交互)/LL(F加性)", point=p["point"], lo=p["lo"], hi=p["hi"],
                     delta=cfg["34_relative_ll"], label=zh(p["verdict"]["label"]), stable=zh(st),
                     note=f"最终结论：{s34.get('conclusion', '缺失')}"))
    return rows


def fmt(x: float) -> str:
    a = abs(x)
    return f"{x:.0f}" if x == 0 else f"{x:.3f}" if a >= 0.01 else f"{x:.4f}"


def chart_row(r: dict) -> str:
    lo_edge = min(r["lo"], -r["delta"], 0.0)
    hi_edge = max(r["hi"], r["delta"])
    pad = (hi_edge - lo_edge) * 0.08
    a, b = lo_edge - pad, hi_edge + pad

    def pos(x):
        return f"{100 * (x - a) / (b - a):.2f}%"
    good = r["label"] in SUPPORT_LABELS
    dx = 100 * (r["delta"] - a) / (b - a)
    return f"""<a class="row" href="#{r['view']}">
<div class="lab"><b>{r['id']}</b> {esc(r['q'])}<span>{esc(r['metric'])}</span></div>
<div class="plot"><div class="track">
<i class="zone" style="left:{pos(r['delta'])}"></i><i class="zero" style="left:{pos(0)}"></i>
<i class="ci" style="left:{pos(r['lo'])};width:calc({pos(r['hi'])} - {pos(r['lo'])})"></i>
<i class="pt" style="left:{pos(r['point'])}"></i></div>
<div class="ticks"><span class="l" style="left:{pos(0)}">0</span><span class="{'l' if dx > 75 else 'r'}" style="left:{pos(r['delta'])}">δ {fmt(r['delta'])}</span></div></div>
<div class="val"><strong class="{'yes' if good else ''}">{esc(r['label'])}</strong>
<span>{fmt(r['point'])}　[{fmt(r['lo'])}, {fmt(r['hi'])}]</span>
<span>稳定子集：{esc(r['stable'])}</span></div>
<p class="note">{esc(r['note'])}</p></a>"""


def open_questions(path: Path) -> list[tuple[str, str]]:
    rows = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            c = cells(line) if line.startswith("| 2026-12-16") else None
            if c and len(c) >= 4 and c[3].startswith("待确认"):
                rows.append((c[1], c[2]))
    return rows


def head_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "未知"


# ---------- Page ----------

CSS = """
:root{color-scheme:light dark;--bg:light-dark(#fff,#1a1a19);--ink:light-dark(#111,#ecebe6);--mute:light-dark(#55554f,#a9a8a0);
--plane:light-dark(#d8d8d4,#2b2b29);--line:light-dark(#c4c4bf,#3a3a37);--hi:#ffe600}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
html{scroll-padding-top:72px}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 "Hanken Grotesk","PingFang SC","Microsoft YaHei","Noto Sans SC",sans-serif;overflow-x:clip}
.band{padding-block:clamp(24px,4vw,56px);padding-inline:max(5vw,16px)}
.wrap{max-width:1240px;margin:0 auto}
header.band{background:var(--plane)}
.kicker{font-size:14px;color:var(--mute);margin:0 0 12px}
h1{font-size:clamp(30px,4.6vw,50px);line-height:1.08;font-weight:600;margin:0 0 14px;max-width:22em}
.lede{max-width:46em;margin:0;color:var(--ink)}
nav{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line)}
nav .scroll{display:flex;gap:4px;padding:8px max(5vw,16px);max-width:calc(1240px + 10vw);margin:0 auto}
nav a{flex:none;display:inline-flex;align-items:center;min-height:44px;padding:0 14px;border-radius:6px;color:var(--ink);text-decoration:none;font-weight:500}
nav a[aria-current=page]{background:var(--ink);color:var(--bg)}
nav a:focus-visible,a.row:focus-visible{outline:3px solid var(--hi);outline-offset:2px}
pre,.scroll{overflow-x:auto}code{overflow-wrap:anywhere;font-size:.92em;background:var(--plane);padding:0 .25em;border-radius:3px}
pre{background:var(--plane);padding:12px;border-radius:6px;font-size:13px;white-space:pre-wrap}pre code{background:none;padding:0}
.chart{display:grid;gap:0;margin-top:8px;border-top:2px solid var(--ink)}
a.row{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1.4fr) minmax(0,.9fr);gap:8px 28px;align-items:center;padding:20px 0;border-bottom:1px solid var(--line);color:inherit;text-decoration:none}
a.row:hover .lab b{text-decoration:underline}
.lab{font-size:17px}.lab b{font-size:22px;margin-right:6px}.lab span{display:block;font-size:14px;color:var(--mute);margin-top:2px}
.plot{padding-bottom:22px;position:relative}
.track{position:relative;height:34px;background:var(--plane);border-radius:3px;overflow:hidden}
.track i{position:absolute;top:0;bottom:0;display:block}
.zone{right:0;background:var(--hi);opacity:.9}
.zero{width:2px;margin-left:-1px;background:var(--ink)}
.ci{top:14px!important;bottom:14px!important;background:var(--ink);min-width:2px}
.pt{width:14px;height:14px;top:10px!important;margin-left:-7px;border-radius:50%;background:var(--ink);border:2px solid var(--bg)}
.ticks{position:relative;height:20px;font-size:13px;color:var(--mute)}.ticks span{position:absolute;top:2px;white-space:nowrap}.ticks .l{transform:translateX(calc(-100% - 4px))}.ticks .r{margin-left:4px}
.val{display:grid;gap:2px;font-size:14px;color:var(--mute)}.val strong{font-size:17px;color:var(--ink)}
.val strong.yes{background:var(--hi);color:#111;justify-self:start;padding:0 6px;border-radius:3px}
.note{grid-column:1/-1;margin:0;font-size:14px;color:var(--mute)}
.key{font-size:14px;color:var(--mute);margin:14px 0 0}
.cols{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:40px}
h2{font-size:clamp(24px,3vw,32px);line-height:1.15;margin:0 0 16px;font-weight:600}
h3{font-size:21px;margin:32px 0 10px;font-weight:600}h4{font-size:18px;margin:24px 0 8px}h5,h6{font-size:16px;margin:20px 0 6px}
.doc{max-width:1240px;margin:0 auto}.doc p,.doc li{max-width:72ch}
.ask ol{padding-left:1.2em}.ask li{margin-bottom:14px}.ask b{display:block}
table{border-collapse:collapse;font-size:14px;margin:8px 0 16px}
th,td{border-bottom:1px solid var(--line);padding:6px 10px;text-align:left;vertical-align:top}
th{border-bottom:2px solid var(--ink);font-weight:600;white-space:nowrap}
td{min-width:4em}
figure{margin:16px 0}.fig{background:#fff;padding:8px;border-radius:6px}.fig svg{max-width:100%;height:auto}figcaption{font-size:14px;color:var(--mute)}
footer{color:var(--mute);font-size:14px;border-top:1px solid var(--line)}
.view[hidden]{display:none}
@media(max-width:760px){a.row,.cols{grid-template-columns:minmax(0,1fr)}.cols{gap:8px}}
@media(max-width:600px){table{font-size:13px}}
"""

SCRIPT = """{
const views=[...document.querySelectorAll('.view')],links=[...document.querySelectorAll('nav a')];
function show(){const h=location.hash.slice(1);const id=views.some(v=>v.id===h)?h:'overview';
for(const v of views)v.hidden=v.id!==id;for(const a of links)a.getAttribute('href')==='#'+id?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current');
if(h&&h===id)window.scrollTo(0,0);}
window.addEventListener('hashchange',show);show();
}"""


def build(out: Path) -> Path:
    reports = common.REPORTS
    rows = overview_rows()
    summary = (reports / "summary.md").read_text(encoding="utf-8")
    supported = [r["id"] for r in rows if r["label"] in SUPPORT_LABELS]
    others = [r["id"] for r in rows if r["label"] not in SUPPORT_LABELS]
    title = (f"四项检验中 {len(supported)} 项获支持：" + "、".join(supported) if supported
             else "四项检验均未获支持") + ("；" + "、".join(others) + " 未获支持" if supported and others else "")
    questions = open_questions(common.REPO_ROOT / "logs" / "open_questions.md")
    ask = "".join(f"<li><b>{inline(t)}</b>{inline(q)}</li>" for t, q in questions) or "<li>没有待确认问题。</li>"
    synth = md_to_html(section(summary, "综合研究结论"), reports, shift=2)
    nav = '<a href="#overview">概览</a>' + "".join(f'<a href="#{h}">{esc(n)}</a>' for h, n, _ in VIEWS)
    views = []
    for h, name, fname in VIEWS:
        path = reports / fname
        body = md_to_html(path.read_text(encoding="utf-8"), reports) if path.is_file() else f"<p>缺失：{esc(fname)}</p>"
        views.append(f'<section class="view band" id="{h}"><div class="doc">{body}</div></section>')
    commit, today = head_commit(), datetime.date.today().isoformat()
    page = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>阶段 3 实验报告</title>
<meta name="claude:search" content="OracleEvo 阶段 3 实验报告：在 SQLite 变异体上检验 oracle 组合、按场景选择、执行分歧和漏检模式四项假设。概览页把每项检验的效应与 95% 区间画在各自的实用差值旁，下面是五份分实验报告和总表，可在顶部标签间切换。类似一份带森林图的研究结果汇编。">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400;500;600&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body>
<header class="band"><div class="wrap"><p class="kicker">OracleEvo 阶段 3 · 协议 OracleEvo-3-v1 · 3.0–3.4</p>
<h1>{esc(title)}</h1>
<p class="lede">每行一项检验：灰条是该检验自己的刻度，黄色区域是达到预先设定的实用差值 δ 的范围，黑线是 95% 区间，圆点是点估计。点进一行看那份报告。</p></div></header>
<nav><div class="scroll">{nav}</div></nav>
<main>
<section class="view band" id="overview"><div class="wrap">
<div class="chart">{''.join(chart_row(r) for r in rows)}</div>
<p class="key">主比较：H 队列、按函数分折、折外结果的整簇自助区间（2,000 次）。各检验单位不同，所以各自一条刻度。</p>
<div class="cols" style="margin-top:40px"><div class="doc"><h2>综合研究结论</h2>{synth}</div>
<div class="ask"><h2>需要你确认</h2><ol>{ask}</ol></div></div></div></section>
{''.join(views)}
</main>
<footer class="band"><div class="wrap">由 <code>python phase3/report_page.py</code> 从 <code>reports/phase3/*.md</code>、<code>phase3/results/v1/*_summary*.json</code> 和 <code>logs/open_questions.md</code> 生成；页面不另算数字。生成于 {today}，提交 {esc(commit)}。</div></footer>
<script>{SCRIPT}</script>
</body></html>
"""
    common.atomic_write_text(out, page)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="把阶段 3 的报告和结果摘要合成一个自包含的 HTML 页面（不另算数字）。")
    parser.add_argument("--out", type=Path, default=common.REPORTS / "index.html", help="输出路径，默认 reports/phase3/index.html")
    args = parser.parse_args(argv)
    path = build(args.out)
    print(f"wrote {path} ({path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
