import pandas as pd

from phase3.exp35 import posthoc


def _val():
    rows = []
    for arm in posthoc.ARMS:
        for slot in range(2):
            rows.append(dict(request_id=f"f0r0-{arm}", fold=0, rep=0, arm=arm, slot=slot,
                             parse_status="ok", exact_id=f"{arm}-{slot}", novelty="new",
                             eligible=(slot == 0)))
    return pd.DataFrame(rows)


def test_funnel_counts_each_stage_once_per_slot():
    val = _val()
    elig = pd.DataFrame([dict(status="G122", target_id="t1", fold=0),
                         dict(status="G122", target_id="t2", fold=0),
                         dict(status="G122", target_id="t3", fold=1)])
    pairs = posthoc.slot_targets(val, elig, "G122")
    assert set(pairs["target_id"]) == {"t1", "t2"}          # fold 1 target not scored
    ct = pd.DataFrame([
        dict(exact_id="M0-0", target_id="t1", n_instantiable=5, n_hit=2, n_ref_alarm=0, confirmed=True, hardcoded=False, covers=True),
        dict(exact_id="M0-0", target_id="t2", n_instantiable=5, n_hit=1, n_ref_alarm=0, confirmed=True, hardcoded=False, covers=True),
        dict(exact_id="M1-0", target_id="t1", n_instantiable=5, n_hit=1, n_ref_alarm=3, confirmed=False, hardcoded=False, covers=False),
        dict(exact_id="M2-0", target_id="t1", n_instantiable=0, n_hit=0, n_ref_alarm=0, confirmed=False, hardcoded=False, covers=False),
    ])
    f = posthoc.funnel(val, pairs, ct)
    assert f["M0"] == dict(slots=2, parsed=2, eligible=1, applicable=1, raw_hit=1,
                           hit_without_ref_alarm=1, confirmed=1, covers=1)
    assert f["M1"]["raw_hit"] == 1 and f["M1"]["hit_without_ref_alarm"] == 0 and f["M1"]["covers"] == 0
    assert f["M2"]["applicable"] == 0
    cov = posthoc.covered(pairs, ct)
    assert cov["targets_covered_any_arm"] == 2
    assert cov["covering_candidates"] == 1
    assert cov["rounds_by_target_and_arm"] == {"t1": {"M0": 1}, "t2": {"M0": 1}}
