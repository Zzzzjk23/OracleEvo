"""Checks against the frozen 3.5 archive. Skipped where the private archive is absent."""
import numpy as np
import pandas as pd
import pytest

from phase3.exp35 import score
from phase3.exp35de import common as c, d1, data as d, outcomes, plan

pytestmark = pytest.mark.skipif(not (c.B35 / "score/G122").exists() or not score.USE_ARROW, reason="needs the local archive and pyarrow")


def test_archived_strict_decisions_are_reproduced_for_all_7223_pairs():
    conf = {k[1:]: v["ok"] for k, v in score._load_cache(c.B35 / "score/confirm_cache.jsonl", score.CONFIRM_KEY).items() if k[0] == "G122"}
    hard = {k[1:]: v["ok"] for k, v in score._load_cache(c.B35 / "score/hardcoded_cache.jsonl", score.CONFIRM_KEY[:3]).items() if k[0] == "G122"}
    old = outcomes.pair_table("G122").set_index(["exact_id", "target_id"])
    n = 0
    for m, mat in d.g122().items():
        for cid, code in zip(mat.cands, mat.code):
            got, want = d1.pair_score(cid, m, mat.db, mat.q, code, conf, hard), old.loc[cid, m]
            assert all(got[k] == want[k] for k in ("n_F1", "n_F2", "n_hit", "n_ref_alarm", "n_confirm_tried", "confirmed", "hardcoded", "unstable_seen", "covers"))
            n += 1
    assert n == 7223


def test_levels_and_losses_match_the_design_table():
    t = outcomes.pair_table("G122")
    assert outcomes.levels(t).value_counts().to_dict() == dict(F1_only=6146, F2_no_hit=875, no_defined=171, raw_rejected=20, strict=11)
    assert outcomes.levels(outcomes.target_table(t)).value_counts().to_dict() == dict(F1_only=87, F2_no_hit=19, raw_rejected=9, strict=7)
    s = outcomes.rejection_summary(outcomes.rejection())
    assert dict(s["pairs"]) == dict(alarm_veto=17, neutral_rule=3, strict=11) and s["raw_events_in_vetoed_pairs"] == 33
    assert s["targets_strict"] == s["targets_if_neutral_rule_ignored"] == 7 and s["neutral_targets_still_covered"] == s["neutral_targets"] == 2


def test_membership_lattice():
    member, scope, band = plan.membership()
    assert band.band.value_counts().to_dict() == dict(B2=331, B1=74, alias=3)
    assert not band.duplicated(["fold", "rep", "target_id"]).any()
    sizes = member.groupby("band").size().to_dict()
    assert sizes == dict(A=120 * 8 * 5, B1=74 * 40, B2=331 * 40, C=122 * 3 * 40)      # empty slots kept, nothing filled in
    b = member[member.band.isin(["B1", "B2"])]
    assert (b.origin_fold != b.target_fold).all() and (member[member.band == "C"].origin_fold == member[member.band == "C"].target_fold).all()
    clean = scope[scope.source == "Gclean"]
    assert len(clean) == 38707 and clean.target_id.nunique() == 122 and clean.groupby("target_id").size().min() == 122
    assert not set(clean.db_id) & set(scope[scope.source == "A"].db_id)


def test_old_panel_grid_and_templates():
    old = d.old_mats()
    assert sum(m.code.size for m in old.values()) == 2374688
    assert sum(bool((m.code == c.HIT).any()) for m in old.values()) == 11
    f1 = [m for m, x in d.g122().items() if x.code.max() == c.F1]
    assert sum(bool((old[m].code == c.HIT).any()) for m in f1) == 1
    f2 = [m for m, x in d.g122().items() if x.code.max() == c.F2]
    assert sum(bool((old[m].code == c.HIT).any()) for m in f2) == 5


def test_overlap_sample_is_stable_and_stratified():
    frame = pd.DataFrame([dict(exact_id=f"e{i % 7}", target_id=f"t{f}", db_id="a", q_idx=i, fold=f) for f, n in ((0, 5), (1, 60), (2, 60)) for i in range(n)])
    s = plan.overlap_sample(frame, 60)
    assert len(s) == 60 and s.groupby("fold").size()[0] == 5
    assert s.equals(plan.overlap_sample(frame.sample(frac=1, random_state=2), 60))
