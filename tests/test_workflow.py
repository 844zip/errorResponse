"""전체 흐름 시험. 규칙 기반 모드로 실행하므로 API 키와 Demo 가 필요 없다."""
import json
import os

os.environ["LLM_MODE"] = "mock"
os.environ["DATA_MODE"] = "snapshot"

import pytest
from langgraph.types import Command

from backend import graph
from backend.providers import RecoveryProvider

SCENARIOS = [f"scn-0{i}" for i in range(1, 6)]


def truth(sid):
    return json.loads((graph.config.ROOT / f"evaluation/ground_truth/{sid}.json").read_text())


def start(sid, exclude=()):
    run = graph.create_run(sid, exclude)
    graph.advance(run, {"run_id": run.id})
    assert not run.error, run.error
    return run


def decide(run, approved):
    graph.advance(run, Command(resume={"approved": approved}))
    assert not run.error, run.error
    return graph.snapshot(run)


@pytest.mark.parametrize("sid", SCENARIOS)
def test_approve_recovers(sid):
    run = start(sid)
    snap = graph.snapshot(run)
    assert snap["status"] == "awaiting_approval" and run.after is None
    assert snap["root_cause"]["category"] == truth(sid)["root_cause_category"]
    assert max(snap["usage"]["tool_calls"].values()) <= 5
    done = decide(run, True)
    assert done["status"] == "completed", done["events"][-5:]
    assert done["verification"]["success"], done["verification"]["checks"]
    assert "근본 원인" in done["report"] and done["invalid_evidence"] == 0


def test_reject_twice_is_manual():
    run = start("scn-01")
    assert decide(run, False)["status"] == "awaiting_approval"
    done = decide(run, False)
    assert done["status"] == "completed" and done["manual"] and run.after is None


def test_recovery_needs_approval():
    with pytest.raises(PermissionError):
        RecoveryProvider().load("scn-01", {"action_type": "stop_blocking_job", "target_service": "batch-worker"}, None)


def test_wrong_action_has_no_recovery_data():
    wrong = {"action_type": "restart_service", "target_service": "batch-worker"}
    assert RecoveryProvider().load("scn-01", wrong, {"approved": True}) is None


def test_missing_key_evidence_is_uncertain():
    run = start("scn-01", exclude=truth("scn-01")["key_evidence_ids"])
    snap = graph.snapshot(run)
    assert snap["uncertain"] and snap["status"] == "completed" and snap["proposal"] is None
