"""用谓词池和两套表结构实例化模板目录，生成 prover/instances/*.sql 和 instances.jsonl。

模板目录：prover/templates/*.yaml（家族、模板、谓词、表结构）。每个模板 × 每个谓词 × 每套表结构
生成一个实例；不含谓词位的模板只按表结构实例化。输出是确定的：同样的模板目录总是生成同样的文件。

    python prover/instantiate.py            # 写 prover/instances/
    python prover/instantiate.py --check    # 只检查已有文件是否与模板目录一致
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
DEFAULT_TEMPLATES = HERE / "templates"
DEFAULT_OUT = HERE / "instances"

# 谓词里对外层 t0.c0 的引用：{c0} 或 {t0.c0}
_C0_RE = re.compile(r"\{(t0\.)?c0\}")
# 模板里的谓词位：{P} 或 {P_c0=<常量>}
_SLOT_RE = re.compile(r"\{P(?:_c0=([^}]+))?\}")


@dataclass
class Instance:
    instance_id: str
    family: str
    template_id: str
    predicate_id: str          # 不含谓词位的模板记 "-"
    tier: str                  # 谓词复杂度；不含谓词位的记 "-"
    schema_variant: str
    polarity: str              # positive | negative
    dialect_sensitive: bool
    q1: str
    q2: str
    ddl: list[str] = field(default_factory=list)
    note: str = ""


def render_predicate(pred_sql: str, c0_value: str | None = None) -> str:
    """把谓词里的 {c0}/{t0.c0} 换成列引用（c0_value 为 None）或常量。"""
    def sub(m: re.Match) -> str:
        if c0_value is not None:
            return c0_value
        return "t0.c0" if m.group(1) else "c0"
    return _C0_RE.sub(sub, pred_sql)


def fill_template(text: str, pred_sql: str | None) -> str:
    def sub(m: re.Match) -> str:
        if pred_sql is None:
            raise ValueError(f"template uses a predicate slot but no predicate given: {text!r}")
        return render_predicate(pred_sql, m.group(1))
    out = _SLOT_RE.sub(sub, text)
    if "{" in out or "}" in out:
        raise ValueError(f"unfilled placeholder in {out!r}")
    return " ".join(out.split())


def uses_predicate(tpl: dict) -> bool:
    return bool(_SLOT_RE.search(tpl["q1"]) or _SLOT_RE.search(tpl["q2"]))


def table_ddl(name: str, table: dict) -> str:
    cols = [f"{c['name']} {c['type']}" + (" NOT NULL" if c.get("not_null") else "")
            for c in table["columns"]]
    if table.get("primary_key"):
        cols.append(f"PRIMARY KEY ({', '.join(table['primary_key'])})")
    return f"CREATE TABLE {name} ({', '.join(cols)})"


def schema_ddl(schema: dict) -> list[str]:
    return [table_ddl(name, t) for name, t in schema["tables"].items()]


def load_catalog(templates_dir: Path) -> tuple[list[dict], list[dict], dict]:
    """返回 (家族列表, 谓词列表, 表结构)。家族按文件名、文件内顺序排列。"""
    preds = yaml.safe_load((templates_dir / "predicates.yaml").read_text(encoding="utf-8"))["predicates"]
    schemas = yaml.safe_load((templates_dir / "schemas.yaml").read_text(encoding="utf-8"))["schemas"]
    families: list[dict] = []
    for path in sorted(templates_dir.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and "families" in doc:
            families.extend(doc["families"])
    ids = [t["id"] for f in families for t in f["templates"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate template id")
    return families, preds, schemas


def instantiate(families: list[dict], preds: list[dict], schemas: dict) -> list[Instance]:
    out: list[Instance] = []
    for fam in families:
        for tpl in fam["templates"]:
            pred_list = preds if uses_predicate(tpl) else [None]
            for schema_name, schema in schemas.items():
                for p in pred_list:
                    pid = p["id"] if p else "-"
                    psql = p["sql"] if p else None
                    out.append(Instance(
                        instance_id=f"{tpl['id']}__{pid if p else 'none'}__{schema_name}",
                        family=fam["family"],
                        template_id=tpl["id"],
                        predicate_id=pid,
                        tier=p["tier"] if p else "-",
                        schema_variant=schema_name,
                        polarity=tpl["polarity"],
                        dialect_sensitive=bool(fam.get("dialect_sensitive", False)),
                        q1=fill_template(tpl["q1"], psql),
                        q2=fill_template(tpl["q2"], psql),
                        ddl=schema_ddl(schema),
                        note=tpl.get("note", ""),
                    ))
    return out


def instance_sql(inst: Instance) -> str:
    head = [f"-- instance: {inst.instance_id}",
            f"-- family: {inst.family}  template: {inst.template_id}  predicate: {inst.predicate_id}"
            f"  schema: {inst.schema_variant}  polarity: {inst.polarity}"
            + ("  dialect_sensitive" if inst.dialect_sensitive else "")]
    body = [d + ";" for d in inst.ddl]
    body += ["-- q1", inst.q1 + ";", "-- q2", inst.q2 + ";"]
    return "\n".join(head + body) + "\n"


def write_instances(instances: list[Instance], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.sql"):
        old.unlink()
    for inst in instances:
        (out_dir / f"{inst.instance_id}.sql").write_text(instance_sql(inst), encoding="utf-8",
                                                         newline="\n")
    with open(out_dir / "instances.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for inst in instances:
            fh.write(json.dumps(asdict(inst), ensure_ascii=False) + "\n")


def load_instances(path: Path = DEFAULT_OUT / "instances.jsonl") -> list[Instance]:
    with open(path, encoding="utf-8") as fh:
        return [Instance(**json.loads(line)) for line in fh if line.strip()]


def summary(instances: list[Instance]) -> dict:
    s: dict = {"total": len(instances), "by_polarity": {}, "by_family": {}}
    for i in instances:
        s["by_polarity"][i.polarity] = s["by_polarity"].get(i.polarity, 0) + 1
        key = f"{i.family}/{i.polarity}"
        s["by_family"][key] = s["by_family"].get(key, 0) + 1
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--templates", type=Path, default=DEFAULT_TEMPLATES, help="模板目录")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="实例输出目录")
    ap.add_argument("--check", action="store_true", help="不写文件，只检查已有实例是否一致")
    a = ap.parse_args(argv)
    instances = instantiate(*load_catalog(a.templates))
    if a.check:
        existing = load_instances(a.out / "instances.jsonl")
        ok = [asdict(i) for i in existing] == [asdict(i) for i in instances]
        print("instances up to date" if ok else "instances differ from templates")
        return 0 if ok else 1
    write_instances(instances, a.out)
    print(json.dumps(summary(instances), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
