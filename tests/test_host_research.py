"""Research with an embedding host application and no native executor."""

import json
import shutil
from pathlib import Path

import pytest

from hiveloom import eval_runner, runner
from hiveloom.logging.hive import Hive
from hiveloom.research.service import HostResearch


class Host:
    effects = "deny"
    provider = "external"
    model = "host-model"
    frozen = dict(access="policy.access", filters="filters", budget="budget",
                  actions="actions", model="model")

    def __init__(self):
        self.calls = []
        self.sealed = {}
        self.paths = ["prompt"]
        self.access = False

    def snapshot(self, version):
        assert version in ("base", "next", "stack")
        return dict(
            config=dict(policy=dict(access=version != "base" and self.access),
                        filters=[], budget=1, actions=[], model=self.model, prompt=version),
            changes=[] if version == "base" else self.paths,
            code={"agent.py": f"raise RuntimeError('{version}')\n"},
            prose={"prompt.md": version + "\n"},
        )

    def run(self, case, version, repetition, replay):
        self.calls.append((case.id, version, repetition))
        if self.effects == "replay":
            replay("lookup", {"id": case.id})
        passed = version != "base" or case.input == case.input.upper()
        return dict(events=[dict(type="note_written", payload={})], citations=["source"],
                    tool_calls=[dict(name="lookup")], cost_usd=0.25, passed=passed,
                    output=json.dumps(case.expected))

    def confirm(self, base, finalist, key):
        assert (base, finalist) == ("base", "next")
        if key not in self.sealed:
            self.sealed[key] = True
            raise InterruptedError
        return self.sealed[key]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("native execution")

    monkeypatch.setattr(runner, "run_harness", forbidden)
    monkeypatch.setattr(eval_runner, "probe_model", forbidden)
    lab = tmp_path / "lab"
    shutil.copytree(Path(__file__).parent / "fixtures/harnesses/signal-lab", lab)
    cases = lab / "data/cases.json"
    cases.write_text(json.dumps(json.loads(cases.read_text())[:3]))
    host = Host()

    def start(**kwargs):
        return HostResearch(tmp_path / "study", lab / "eval.yaml", host, "base", **kwargs)

    return host, start, lab


def test_measure_resume_review_and_sealed_confirmation(setup):
    host, start, lab = setup
    before = (lab / "harness.yaml").read_bytes()
    study = start()
    partial = study.evaluate("base", max_cells=1)
    with pytest.raises(ValueError):
        eval_runner.resume_eval(partial.eval_run_id)
    base = start().evaluate("base")
    assert len(host.calls) == 3
    assert base.cells[0].effective_model == host.model
    assert sum(c.cost_usd for c in base.cells) == 0.75
    assert "source" in Path(base.cells[0].trace_path).read_text()
    study.evaluate("next", max_cells=1)
    study = start()
    study.evaluate("next")
    assert len(host.calls) == 6 and all(rep == 0 for _, _, rep in host.calls)
    comparison = study.compare("next")
    assert comparison["pairing"]["matched_count"] == 3
    assert comparison["final_success"]["mean_delta"] == 1
    assert study.signal("base").quality.failures == 3
    signal = study.signal("next")
    assert signal.quality.successes == 3 and signal.quality.avg_cost_usd == 0.25
    with Hive() as hive:
        assert len(hive.eval_pairs(study.key, "base", "next")) == 3
        runs = hive.feature_population(study.key, version="next")
        assert "tool:lookup" in runs[0]["features"]
    for approvals in ({"approve_code": True}, {"approve_prose": True}):
        with pytest.raises(ValueError, match="approval"):
            study.export("next", **approvals)
    patch = study.export("next", approve_code=True, approve_prose=True)
    assert "--- a/agent.py" in patch and "+++ b/prompt.md" in patch
    assert not host.sealed
    with pytest.raises(InterruptedError):
        study.finish("next")
    with pytest.raises(ValueError):
        start().evaluate("stack")
    with pytest.raises(ValueError):
        start().finish("base")
    assert start().finish("next") is True
    assert study.finish("next") is True and len(host.sealed) == 1
    assert (lab / "harness.yaml").read_bytes() == before
    assert not (lab / "agent.py").exists()
    with Hive() as hive:
        assert not hive.list_proposals()


def test_frozen_parent_and_effective_drift(setup):
    host, start, _ = setup
    study = start()
    study.evaluate("base")
    host.paths = ["policy"]
    with pytest.raises(ValueError, match="frozen"):
        study.evaluate("stack")
    host.paths = ["prompt"]
    study.evaluate("next")
    host.access = True
    with pytest.raises(ValueError, match="frozen"):
        study.evaluate("stack")
    with pytest.raises(ValueError, match="frozen"):
        study.export("next", approve_code=True, approve_prose=True)
    assert len(host.calls) == 6


def test_policy_and_missing_fixture(setup, tmp_path):
    from hiveloom.research.execution import ReplayStore

    host, start, _ = setup
    host.effects = "allow"
    with pytest.raises(ValueError, match="effects"):
        start()
    host.effects = "replay"
    empty = tmp_path / "empty.jsonl"
    empty.touch()
    with pytest.raises(ValueError, match="missing replay fixture"):
        start(fixtures=ReplayStore(empty)).evaluate("base")


def test_missing_evidence(setup):
    host, start, _ = setup
    host.run = lambda *args: {"passed": True}
    with pytest.raises(ValueError, match="incomplete"):
        start().evaluate("base")


def test_replay_and_working_set_are_pinned(setup, tmp_path):
    from hiveloom.research.execution import ReplayStore

    host, start, lab = setup
    host.effects = "replay"
    cases = lab / "data/cases.json"
    records = json.loads(cases.read_text())
    trace = tmp_path / "trace.jsonl"
    trace.write_text("".join(
        json.dumps(dict(type=kind, payload=dict(id=row["id"], name="lookup",
                                               input={"id": row["id"]}))) + "\n"
        for row in records for kind in ("tool_call", "tool_result")
    ))
    fixtures = ReplayStore(tmp_path / "fixtures.jsonl")
    assert fixtures.build([str(trace)], {"lookup"}) == 3
    study = start(fixtures=fixtures)
    assert study.evaluate("base").status == "completed"
    cases.write_text(json.dumps(records[:-1]))
    with pytest.raises(ValueError, match="working"):
        study.evaluate("next")
    fixtures.path.write_text("")
    with pytest.raises(ValueError, match="policy"):
        start(fixtures=ReplayStore(fixtures.path))
    assert len(host.calls) == 3


def test_reject_nonaggregate_and_changed_version(setup):
    host, start, _ = setup
    study = start()
    study.evaluate("base")
    study.evaluate("next")
    host.paths = ["other"]
    with pytest.raises(ValueError, match="version changed"):
        study.finish("next")
    host.paths = ["prompt"]
    host.confirm = lambda *args: {"cases": ["private"]}
    with pytest.raises(ValueError, match="aggregate"):
        study.finish("next")
    assert "private" not in study.path.read_text()


def test_frozen_declaration_required(setup):
    host, start, _ = setup
    host.frozen = {}
    with pytest.raises(ValueError, match="frozen"):
        start()


@pytest.mark.parametrize("bad", [
    {"passed": 1}, {"cost_usd": -1}, {"cost_usd": float("nan")},
    {"events": [{"type": "run_finished", "payload": {}}]}, {"tool_calls": [{}]},
])
def test_invalid_result_is_not_a_verdict(bad):
    from hiveloom.research.evaluation import HostResult

    result = dict(events=[], citations=[], tool_calls=[], cost_usd=0, passed=True, output="")
    with pytest.raises(ValueError):
        HostResult.model_validate(result | bad)


def test_separate_prose_patch_and_review_paths():
    from hiveloom.research.execution import HostSnapshot, review_patch

    base = HostSnapshot(config={}, changes=[], code={}, prose={"p.md": "one"})
    proposed = base.model_copy(update={"prose": {"p.md": "two"}})
    patch = review_patch(base, proposed, approve_code=False, approve_prose=True)
    assert "-one\n" in patch and "+two\n" in patch
    with pytest.raises(ValueError, match="path"):
        HostSnapshot(config={}, changes=[], code={"../escape": ""}, prose={})


def test_effective_frozen_values_are_type_sensitive():
    from hiveloom.evolve.evolver import check_frozen_config

    with pytest.raises(ValueError, match="frozen"):
        check_frozen_config({"access": False}, {"access": 0}, [], {"access"})
    with pytest.raises(ValueError, match="missing"):
        check_frozen_config({"roles": [None]}, {"roles": []}, [], {"roles.0"})


def test_repetition_and_declared_identity(setup):
    host, start, lab = setup
    spec = lab / "eval.yaml"
    spec.write_text(spec.read_text().replace("repetitions: 1", "repetitions: 2"))
    study = start()
    study.evaluate("base", max_cells=2)
    assert [rep for _, _, rep in host.calls] == [0, 1]
    with pytest.raises(ValueError, match="complete"):
        study.evaluate("next")
    host.model = "other"
    with pytest.raises(ValueError, match="policy"):
        start()
