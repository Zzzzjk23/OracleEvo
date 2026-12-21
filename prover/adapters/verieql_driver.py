"""在 VeriEQL 自己的虚拟环境里跑一次有界验证（一个边界大小），把结果以 JSON 打到标准输出。

由 prover/adapters/verieql.py 调用，不单独使用。逻辑照搬 VeriEQL artifact 的
cli_within_timeout.verify()：建库 → 加完整性约束 → analyze → 按异常类型归类。
输入（标准输入，JSON）：{"home": VeriEQL 目录, "schema": {...}, "constraints": [...] 或 null,
"q1": ..., "q2": ..., "bound": k}。

    /opt/verieql-venv/bin/python -I prover/adapters/verieql_driver.py --help
"""
from __future__ import annotations

import argparse
import json
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.parse_args()
    req = json.load(sys.stdin)
    sys.path.insert(0, req["home"])
    from environment import Environment  # noqa: E402  VeriEQL 的模块
    import errors as E  # noqa: E402

    t0 = time.monotonic()
    out = {"state": None, "err": None, "counterexample": None}
    with Environment(timer=True, generate_code=True) as env:
        for name, attrs in req["schema"].items():
            env.create_database(attrs, bound_size=req["bound"], name=name)
        if req.get("constraints"):
            env.add_constraints(req["constraints"])
        env.save_checkpoints()
        env.reload_checkpoints()
        try:
            result = env.analyze(req["q1"], req["q2"])
            out["state"] = "EQUIV" if result else "NON_EQUIV"
        except E.NotEquivalenceError as e:
            out["state"], out["err"] = "NON_EQUIV", str(e)
        except E.SyntaxError as e:
            out["state"], out["err"] = "SYN_ERR", str(e)
        except TimeoutError as e:
            out["state"], out["err"] = "TIMEOUT", str(e)
        except E.NotSupportedError as e:
            out["state"], out["err"] = "NOT_SUP_ERR", str(e)
        except E.UnknownError as e:
            out["state"], out["err"] = "UNKNOWN", str(e)
        except NotImplementedError as e:
            out["state"], out["err"] = "NOT_IMPL_ERR", str(e) or "NotImplementedError"
        except Exception as e:  # noqa: BLE001 - 与 artifact 一致，其余异常归 OTHER_ERR
            out["state"], out["err"] = "OTHER_ERR", f"{type(e).__name__}: {e}"
        if isinstance(getattr(env, "sql_code", None), str):
            out["counterexample"] = env.sql_code[:4000]
    out["seconds"] = round(time.monotonic() - t0, 3)
    sys.stdout.write("\n@@VERIEQL_RESULT@@" + json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
