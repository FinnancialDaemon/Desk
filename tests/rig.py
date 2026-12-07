"""A run-job rig: settings, active profile, a dry run on record, an outbox in tmp, fake source and host."""
import json
import re
import uuid
from datetime import datetime, timezone

from desk import profile as P
from desk import settings as S
from desk.clock import FakeClock
from desk.outbox import Outbox
from desk.pipeline import RunJob
from fakes import FakeHost
from fixtures import PROFILE_RAW, FakeSource, draft
from memstore import MemStore
from test_settings_profile import fill

NOW = datetime(2026, 3, 3, 12, 0, tzinfo=timezone.utc)


def counsel(*verdicts):
    """A callable reply for the Counsel: the verdicts in order (last repeats), answering the round the prompt asks for."""
    seq = list(verdicts)
    i = {"n": 0}

    def reply(prompt):
        v = seq[min(i["n"], len(seq) - 1)]
        i["n"] += 1
        rnd = int(re.search(r"This is round (\d+)", prompt).group(1))
        if isinstance(v, str):
            v = {"verdict": v, "concerns": [{"severity": "low", "text": f"concern {v}"}]}
        return json.dumps({**v, "round": rnd})
    return reply


def rig(tmp_path, analyst=None, counsel_replies=None, source=None, store=None, dry=True, host=None, settings=None, profile=True, **over):
    store = store or MemStore()
    st = settings or S.Settings(tmp_path)
    if settings is None:
        fill(st)
        for k, v in over.items():
            st.set(k.replace("__", "."), v)
    if profile:
        h = P.save(tmp_path, PROFILE_RAW)
        P.use(tmp_path, h)
    prof = P.active(tmp_path)
    if dry:
        rid = str(uuid.uuid4())
        store.insert_run(rid, "dry", NOW, "x"); store.finish_run(rid, NOW, True, "done", 1, 0, 0)
    src = source or FakeSource()
    host = host or FakeHost({"analyst": analyst or [json.dumps(draft())], "counsel": counsel_replies or [counsel("approve")]})
    job = RunJob(store, st, src, host, FakeClock(NOW), Outbox(tmp_path), prof, instance_id="desk")
    return job, store, st, host, src


def bundles(tmp_path):
    return [json.loads(p.read_text()) for p in sorted((tmp_path / "outbox").glob("*.bundle.json"))] if (tmp_path / "outbox").exists() else []
