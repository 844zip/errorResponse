"""데이터 공급자. 조사 Tool 은 data/scenarios 만 읽고, 정답(evaluation/)은 읽지 않는다."""
import json
import sys
import time

from . import config

SCENARIOS = config.ROOT / "data/scenarios"
RECOVERY = config.ROOT / "data/recovery"


def _read(path):
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def list_scenarios():
    if config.DATA_MODE == "live":
        return [{"scenario_id": "live", "title": "실시간 조회 (실험적)", "summary": "최근 10분을 이전 10분과 비교합니다.",
                 "provenance": "OpenSearch / Prometheus / Jaeger 직접 조회"}]
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(SCENARIOS.glob("scn-*/alert.json"))]


class SnapshotProvider:
    def __init__(self, scenario_id, exclude_ids=()):
        alerts = {a["scenario_id"]: a for a in list_scenarios()}
        if scenario_id not in alerts:  # 경로 조작 방지
            raise KeyError(scenario_id)
        self.scenario_id, self.alert = scenario_id, alerts[scenario_id]
        skip = set(exclude_ids)
        self.baseline = [r for r in _read(SCENARIOS / "baseline.jsonl") if r["id"] not in skip]
        self.incident = [r for r in _read(SCENARIOS / scenario_id / "incident.jsonl") if r["id"] not in skip]


class LiveProvider:
    """실행 중인 OpenTelemetry Demo 백엔드를 직접 조회한다 (실험적, 복구 시뮬레이션 없음)."""

    def __init__(self, scenario_id="live", exclude_ids=()):
        sys.path.insert(0, str(config.ROOT / "scripts"))
        import collect_logs
        import collect_metrics
        import collect_traces
        from sanitize import sanitize

        self.scenario_id = "live"
        self.alert = list_scenarios()[0]
        end = time.time() - 30

        def load(start, stop):
            out = []
            for kind, module in (("log", collect_logs), ("metric", collect_metrics), ("span", collect_traces)):
                for r in sanitize(module.collect(start, stop))[0]:
                    if kind == "span":
                        r["span_kind"] = r.get("kind")
                    r["kind"] = kind
                    if kind == "log" and not r["service"] and "postgresql.pid" in r["attributes"]:
                        r["service"] = "astronomy-db"
                    out.append(r)
            return out

        self.baseline = load(end - 1200, end - 600)
        self.incident = load(end - 600, end)


def get_provider(scenario_id, exclude_ids=()):
    cls = LiveProvider if config.DATA_MODE == "live" else SnapshotProvider
    return cls(scenario_id, exclude_ids)


class RecoveryProvider:
    """승인 이후에만, 검증된 조치와 일치할 때만 복구 후 데이터를 돌려준다."""

    def load(self, scenario_id, proposal, approval):
        if not approval or approval.get("approved") is not True:
            raise PermissionError("사용자 승인 없이 복구 데이터를 조회할 수 없습니다.")
        if scenario_id == "live":
            return None
        verified = json.loads((RECOVERY / "verified.json").read_text())
        wanted = {"action_type": proposal["action_type"], "target_service": proposal["target_service"]}
        if wanted not in verified.get(scenario_id, []):
            return None
        return _read(RECOVERY / f"{scenario_id}.jsonl")
