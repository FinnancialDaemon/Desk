#
# test_prompt_limits.py
# Description: the Analyst must be told the limits of the ACTIVE
#   Validator profile. No threshold may be written in the role file,
#   so the prompt and the Validator can never drift apart.
#
import json
import re

from desk import profile as P
from desk import prompts
from desk import validator as V
from fixtures import PROFILE_RAW, draft, snapshot
from rig import bundles, rig

OWNER = {**PROFILE_RAW, "min_risk_reward": "2.0", "stop_atr_min": "0.75",
         "stop_atr_max": "2.50", "max_entry_valid_sessions": 2,
         "max_entry_dist_pct": "5.0", "text_max_chars": 500,
         "list_max_items": 6}


def _prompt(raw):
    return prompts.analyst_prompt(
        prompts.load_role("analyst"), {"origin": "system"},
        snapshot(), P.parse(raw))


def _limits(text):
    return text.split(prompts.LIMITS_TITLE)[1].split("\n## ")[0]


def test_the_prompt_states_the_active_profile():
    block = _limits(_prompt(OWNER))
    for want in ("V1", "500", "6 items", "V3", "15 sessions", "V4",
                 "2 sessions", "V5", "5.0%", "V6", "0.75", "2.50",
                 "V7", "2.0", "V8", "5000000"):
        assert want in block, want


def test_another_profile_gives_another_prompt():
    a, b = _limits(_prompt(OWNER)), _limits(_prompt(PROFILE_RAW))
    assert a != b
    assert "at least 1.5" in b and "at least 1.5" not in a


def test_the_role_file_holds_no_threshold_of_its_own():
    role = prompts.load_role("analyst")
    for bad in (r"\b1\.5\b", r"\b0\.5\b", r"3\.0x", r"\b600 char",
                r"\b8 items", r"most 3 sessions"):
        assert not re.search(bad, role), bad
    assert prompts.LIMITS_TITLE.strip("# ") in role


def test_a_plan_below_the_owner_minimum_is_refused():
    # entry 100, stop 98: target 103.2 is 1.6 to 1
    d = draft(stop_price="98", target_price="103.2",
              entry_zone={"low": "99", "high": "101"})
    snap = snapshot()
    rules = {r["rule"]: r["passed"]
             for r in V.validate(d, snap, P.parse(OWNER))["rules"]}
    loose = {r["rule"]: r["passed"]
             for r in V.validate(d, snap, P.parse(PROFILE_RAW))["rules"]}
    assert rules["V7"] is False and loose["V7"] is True


def test_a_real_run_tells_and_enforces_the_owner_minimum(tmp_path):
    low = json.dumps(draft(stop_price="98", target_price="103.2"))
    job, _, _, host, _ = rig(tmp_path, analyst=[low])
    job.profile = P.parse(OWNER)
    res = job.run("real", "scheduler")
    asked = [c["prompt"] for c in host.calls if c["role"] == "analyst"]
    assert len(asked) == 2
    assert all("at least 2.0" in _limits(p) for p in asked)
    assert res.outcomes == {"scr:i1": "invalid"}
    [b] = bundles(tmp_path)
    assert b["bundle"]["thesis"] is None
