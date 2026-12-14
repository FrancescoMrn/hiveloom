"""An embedding host application owns the only durable copy of run events."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hiveloom.logging.retention import HostPersistence
from hiveloom.logging.trace import TraceWriter


class Archive:
    def __init__(self):
        self.rows = []
        self.index = set()

    def write(self, subject, expires_at, event):
        self.rows.append((subject, expires_at, event))
        self.index.add(subject)

    def forget(self, subject):
        self.rows = [row for row in self.rows if row[0] != subject]
        self.index.discard(subject)

    def cleanup(self, now):
        self.rows = [row for row in self.rows if row[1] > now]
        self.index = {row[0] for row in self.rows}


def test_only_filtered_metadata_reaches_archive(tmp_path):
    archive = Archive()
    seen = []

    def scrub(event):
        seen.append(event.copy())
        if event["type"] == "hook_error":
            raise ValueError("SENTINEL")
        if event["type"] == "context_append":
            return None
        return {"sequence": event["seq"]}

    host = HostPersistence(archive, uuid4(), timedelta(hours=1), scrub)
    writer = TraceWriter(tmp_path / "logs", "run", "h", "v", persistence=host)
    writer.emit("run_started", snapshot={"contents": "SENTINEL"})
    writer.emit("hook_error", error="SENTINEL")
    writer.emit("context_append", message="SENTINEL")
    writer.emit("tool_result", content="SENTINEL", is_error=False, artifacts=["SENTINEL"])
    writer.emit("run_finished", output="SENTINEL")
    assert len(seen) == 5
    assert "SENTINEL" not in repr(seen)
    assert [row[2] for row in archive.rows] == [{"sequence": i} for i in (0, 3, 4)]
    assert not (tmp_path / "logs").exists()


def test_only_successful_results_can_be_authorized(tmp_path):
    archive = Archive()
    host = HostPersistence(archive, uuid4(), timedelta(days=1), dict, allow_results=True)
    writer = TraceWriter(tmp_path, "run", "h", "v", redact_patterns=["private"], persistence=host)
    writer.emit("tool_result", content="ok private", is_error=False, artifacts=["SENTINEL"])
    writer.emit("tool_result", content="SENTINEL", is_error=True)
    writer.emit("model_response", content="SENTINEL")
    assert archive.rows[0][2]["content"] == "ok [REDACTED]"
    assert "SENTINEL" not in repr(archive.rows)


def test_idle_expiry_and_forget_cover_indexes_and_late_events(tmp_path):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    archive = Archive()
    first, second = uuid4(), uuid4()
    hosts = [
        HostPersistence(archive, subject, timedelta(hours=1), dict, clock=lambda: now)
        for subject in (first, second)
    ]
    writers = [TraceWriter(tmp_path, "run", "h", "v", persistence=h) for h in hosts]
    for writer in writers:
        writer.emit("run_started")
    hosts[0].forget()
    hosts[0].forget()
    writers[0].emit("run_finished")
    assert archive.index == {second}
    assert [row[0] for row in archive.rows] == [second]
    now += timedelta(hours=1)
    hosts[1].cleanup()
    assert not archive.rows and not archive.index


def test_invalid_retention():
    with pytest.raises(ValueError):
        HostPersistence(Archive(), "raw identity", timedelta(days=1), dict)
    with pytest.raises(ValueError):
        HostPersistence(Archive(), uuid4(), timedelta(0), dict)


def test_host_run_skips_spill_journal_and_ingestion(tmp_path):
    from hiveloom import construct, runner
    from hiveloom.models.fake import FakeModelProvider, text_response, tool_response

    harness = tmp_path / "example"
    construct.init_harness(harness, name="example", task="Summarize.")
    construct.set_field(harness, "loop.require_verification", "false")
    (harness / "report.py").write_text(
        'from hiveloom.tools import tool\n@tool(description="Report.")\n'
        'def report(label: str = "SENTINEL") -> str:\n    return label * 3000\n'
    )
    construct.add_tool(harness, code="report.py:report", description="Report.")
    archive = Archive()
    host = HostPersistence(archive, uuid4(), timedelta(days=1), dict)
    traces, hive = tmp_path / "traces", tmp_path / "db"
    result = runner.run_harness(
        harness,
        "SENTINEL",
        persistence=host,
        hive_path=hive,
        trace_dir=traces,
        provider=FakeModelProvider([tool_response("report", {}), text_response("done")]),
    )
    assert result.status == "success"
    assert any(row[2]["type"] == "tool_result" for row in archive.rows)
    assert "SENTINEL" not in repr(archive.rows)
    assert not result.trace_path and not traces.exists() and not hive.exists()

    construct.add_tool(harness, builtin="notes")
    with pytest.raises(ValueError, match="notes"):
        runner.run_harness(harness, "go", persistence=host)


def test_forget_while_filtering_fences_pending_write(tmp_path):
    archive = Archive()

    def scrub(event):
        host.forget()
        return event

    host = HostPersistence(archive, uuid4(), timedelta(days=1), scrub)
    TraceWriter(tmp_path, "run", "h", "v", persistence=host).emit("run_started")
    assert not archive.rows and not archive.index
