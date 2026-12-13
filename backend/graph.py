"""LangGraph 워크플로우: Router → 병렬 ReAct → Supervisor → Evaluator → 승인 → 시뮬레이션 → 검증 → 보고서."""
import operator
import threading
import uuid
from datetime import datetime, timezone
from typing import Annotated, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from . import config, report
from .analysis import compare
from .brains import BudgetExceeded, make_brain
from .providers import RecoveryProvider, get_provider
from .tools import AGENT_TOOLS, Toolbox


class State(TypedDict, total=False):
    run_id: str
    triage: dict
    experts: list
    findings: Annotated[list, operator.add]
    root_cause: dict
    invalid_evidence: int
    extra_rounds: int
    missing: str
    uncertain: bool
    next_step: str
    proposal: dict
    history: list
    rejections: int
    approval: dict
    manual: bool
    verification: dict
    report: str


class Run:
    """체크포인트에 넣지 않는 실행별 객체."""

    def __init__(self, scenario_id, exclude_ids=()):
        self.id = uuid.uuid4().hex[:12]
        self.provider = get_provider(scenario_id, exclude_ids)
        self.toolbox = Toolbox(self.provider)
        self.brain = make_brain()
        self.tool_calls = {a: [] for a in AGENT_TOOLS}
        self.events = []
        self.after = None
        self.error = None
        self.busy = False
        self.finalized = False
        self.lock = threading.Lock()

    def log(self, step, message):
        self.events.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "step": step, "message": message})


RUNS: dict[str, Run] = {}


def rejected_actions(state):
    return sorted({h["action_type"] for h in state.get("history", [])})


def triage_node(state):
    run = RUNS[state["run_id"]]
    t = run.brain.triage(run.provider.alert, run.toolbox.overview(), run.toolbox.services()).model_dump()
    t["experts"] = sorted(set(t["experts"])) or ["app"]
    run.log("triage", f"{t['severity']} · 조사 담당: {', '.join(t['experts'])}")
    return {"triage": t, "experts": t["experts"], "extra_rounds": 0, "history": [], "rejections": 0}


def fan_out(state):
    return [Send("specialist", {"agent": a, "run_id": state["run_id"], "triage": state["triage"],
                                "missing": state.get("missing", "")}) for a in state["experts"]]


def specialist_node(task):
    run, agent = RUNS[task["run_id"]], task["agent"]
    used = run.tool_calls[agent]

    def remaining():
        return config.MAX_TOOL_CALLS - len(used)

    def call(name, args):
        if remaining() <= 0:
            return {"status": "limit_reached"}
        if name not in AGENT_TOOLS[agent]:
            return {"status": "not_allowed"}
        used.append({"tool": name, "args": args})
        run.log(agent, f"{name}({', '.join(f'{k}={v}' for k, v in args.items())})")
        try:
            return getattr(run.toolbox, name)(**args)
        except TypeError as e:
            return {"status": "bad_arguments", "detail": str(e)}

    context = {"alert": run.provider.alert, "triage": task["triage"], "need": task["missing"],
               "services": run.toolbox.services(),
               # 최근 변경 기록은 조회 한도와 별도로 기본 제공
               "recent_changes": run.toolbox.get_recent_changes().get("items", [])}
    try:
        finding = run.brain.investigate(agent, context, run.toolbox, call, remaining).model_dump()
    except BudgetExceeded as e:
        finding = {"summary": str(e), "evidence_ids": [], "counter_evidence_ids": [], "missing_data": [str(e)]}
    for key in ("evidence_ids", "counter_evidence_ids"):
        finding[key] = [i for i in finding[key] if i in run.toolbox.evidence]
    run.log(agent, finding["summary"][:200])
    return {"findings": [{"agent": agent, **finding}]}


def supervisor_node(state):
    run = RUNS[state["run_id"]]
    cited = {i for f in state["findings"] for i in f["evidence_ids"] + f["counter_evidence_ids"]}
    evidence = [e for i, e in run.toolbox.evidence.items() if i in cited or e["text"].startswith("[변경]")]
    evidence = evidence or list(run.toolbox.evidence.values())
    try:
        rc = run.brain.conclude(run.provider.alert, state["triage"], state["findings"], evidence[:60],
                                rejected_actions(state)).model_dump()
    except BudgetExceeded as e:
        rc = {"category": "unknown", "root_service": "", "statement": str(e), "confidence": 0, "evidence_ids": [],
              "counter_evidence_ids": [], "rejected_hypotheses": [], "impact": "", "timeline": []}
    known = run.toolbox.evidence
    claimed = rc["evidence_ids"] + rc["counter_evidence_ids"] + [t["evidence_id"] for t in rc["timeline"]]
    invalid = len({i for i in claimed if i not in known})
    for key in ("evidence_ids", "counter_evidence_ids"):
        rc[key] = [i for i in rc[key] if i in known]
    rc["timeline"] = [t for t in rc["timeline"] if t["evidence_id"] in known]
    if not rc["evidence_ids"]:
        rc["category"] = "unknown"
    run.log("supervisor", f"{rc['category']} · {rc['statement'][:150]}")
    return {"root_cause": rc, "invalid_evidence": state.get("invalid_evidence", 0) + invalid}


def evaluator_node(state):
    run, rc = RUNS[state["run_id"]], state["root_cause"]
    cited = [run.toolbox.evidence[i] for i in rc["evidence_ids"]]
    try:
        ev = run.brain.evaluate(rc, state["findings"], cited).model_dump()
    except BudgetExceeded as e:
        ev = {"sufficient": False, "missing": str(e), "next_experts": []}
    if ev["sufficient"] and rc["category"] != "unknown":
        run.log("evaluator", "근거 충분")
        return {"next_step": "remediate", "uncertain": False, "missing": ""}
    extra = state["extra_rounds"]
    experts = [a for a in (ev["next_experts"] or state["experts"]) if len(run.tool_calls[a]) < config.MAX_TOOL_CALLS]
    if extra < config.MAX_EXTRA and experts:
        run.log("evaluator", f"근거 부족 → 추가 조사 {extra + 1}회차: {ev['missing'][:120]}")
        return {"next_step": "investigate", "experts": experts, "extra_rounds": extra + 1, "missing": ev["missing"]}
    run.log("evaluator", "추가 조사 한도 도달 → 원인 불확실")
    return {"next_step": "report", "uncertain": True, "missing": ev["missing"]}


def after_evaluator(state):
    return fan_out(state) if state["next_step"] == "investigate" else state["next_step"]


def remediate_node(state):
    run = RUNS[state["run_id"]]
    try:
        p = run.brain.propose(state["root_cause"], rejected_actions(state)).model_dump()
    except BudgetExceeded:
        return {"proposal": None, "manual": True, "next_step": "report"}
    p["action_id"] = uuid.uuid4().hex[:8]
    run.log("remediate", f"제안: {p['action_type']} → {p['target_service']} (승인 대기)")
    return {"proposal": p, "next_step": "approval"}


def approval_node(state):
    decision = interrupt(state["proposal"])  # 승인 전에는 여기서 중단
    run = RUNS[state["run_id"]]
    approved = decision.get("approved") is True
    history = state["history"] + [{**state["proposal"], "approved": approved}]
    if approved:
        run.log("approval", "사용자 승인")
        return {"approval": {"approved": True, "action_id": state["proposal"]["action_id"]},
                "history": history, "next_step": "execute"}
    rejections = state["rejections"] + 1
    run.log("approval", "사용자 반려" + (" → 대안 제시" if rejections == 1 else " → 수동 대응"))
    return {"history": history, "rejections": rejections, "manual": rejections > 1,
            "next_step": "remediate" if rejections == 1 else "report"}


def execute_node(state):
    run = RUNS[state["run_id"]]
    run.after = RecoveryProvider().load(run.provider.scenario_id, state["proposal"], state["approval"])
    run.log("execute", "복구 시뮬레이션 실행 (실제 서버 변경 없음)")
    return {}


def verify_node(state):
    run = RUNS[state["run_id"]]
    # 검증되지 않은 조치는 상태가 바뀌지 않은 것으로 본다
    after = run.after if run.after is not None else run.provider.incident
    bad = [r for r in run.toolbox.rows if r["anomaly"]]
    now = {(r["service"], r["metric"], str(r["labels"])): r for r in compare(run.provider.baseline, after)}
    checks = []
    for r in bad:
        current = now.get((r["service"], r["metric"], str(r["labels"])))
        checks.append({"service": r["service"], "metric": r["metric"], "unit": r["unit"],
                       "incident": r["incident_max"], "after": current["incident_max"] if current else None,
                       "recovered": bool(current) and not current["anomaly"]})
    errors = lambda rows: sum(r["kind"] == "log" and r["level"] == "ERROR" for r in rows)
    success = run.after is not None and bool(checks) and all(c["recovered"] for c in checks)
    result = {"success": success, "checks": checks,
              "error_logs": {"incident": errors(run.provider.incident), "after": errors(after)}}
    run.log("verify", "복구 확인" if success else "복구 확인 실패")
    if success:
        return {"verification": result, "next_step": "report"}
    experts = [a for a in state["triage"]["experts"] if len(run.tool_calls[a]) < config.MAX_TOOL_CALLS]
    if state["extra_rounds"] < config.MAX_EXTRA and experts:
        return {"verification": result, "next_step": "investigate", "experts": experts,
                "extra_rounds": state["extra_rounds"] + 1, "missing": "승인한 조치로 복구되지 않음. 다른 원인 확인"}
    if state["extra_rounds"] < config.MAX_EXTRA and state["rejections"] == 0:
        # 조회 한도를 다 쓴 경우: 실패한 조치를 제외하고 다시 제안 (새 승인 필요)
        return {"verification": result, "next_step": "remediate", "extra_rounds": state["extra_rounds"] + 1}
    return {"verification": result, "next_step": "report", "uncertain": True}


def report_node(state):
    run = RUNS[state["run_id"]]
    run.log("report", "보고서 초안 작성")
    return {"report": report.build(state, run.provider.alert, run.toolbox.evidence)}


def next_step(state):
    return state["next_step"]


def build_graph():
    g = StateGraph(State)
    for name, fn in [("triage", triage_node), ("specialist", specialist_node), ("supervisor", supervisor_node),
                     ("evaluator", evaluator_node), ("remediate", remediate_node), ("approval", approval_node),
                     ("execute", execute_node), ("verify", verify_node), ("report", report_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "triage")
    g.add_conditional_edges("triage", fan_out, ["specialist"])
    g.add_edge("specialist", "supervisor")
    g.add_edge("supervisor", "evaluator")
    g.add_conditional_edges("evaluator", after_evaluator, ["specialist", "remediate", "report"])
    g.add_conditional_edges("remediate", next_step, ["approval", "report"])
    g.add_conditional_edges("approval", next_step, ["execute", "remediate", "report"])
    g.add_edge("execute", "verify")
    g.add_conditional_edges("verify", lambda s: fan_out(s) if s["next_step"] == "investigate" else s["next_step"],
                            ["specialist", "remediate", "report"])
    g.add_edge("report", END)
    return g.compile(checkpointer=MemorySaver())


GRAPH = build_graph()


def cfg(run_id):
    return {"configurable": {"thread_id": run_id}, "recursion_limit": 60}


def create_run(scenario_id, exclude_ids=()):
    run = Run(scenario_id, exclude_ids)
    RUNS[run.id] = run
    return run


def advance(run, payload):
    """다음 중단점(승인 대기) 또는 끝까지 실행한다."""
    try:
        GRAPH.invoke(payload, cfg(run.id))
    except Exception as e:  # 화면에 표시할 수 있게 기록
        run.error = config.redact(f"{type(e).__name__}: {e}")[:500]
        run.log("error", run.error)
    finally:
        run.busy = False


def snapshot(run):
    snap = GRAPH.get_state(cfg(run.id))
    state = snap.values
    waiting = not run.busy and "approval" in (snap.next or ())
    status = ("failed" if run.error else "running" if run.busy else
              "awaiting_approval" if waiting else "completed" if state.get("report") else "running")
    rc = state.get("root_cause") or {}
    cited = set(rc.get("evidence_ids", []) + rc.get("counter_evidence_ids", []))
    keys = ("triage", "findings", "root_cause", "uncertain", "proposal", "history", "verification", "report",
            "manual", "extra_rounds", "invalid_evidence")
    return {
        "id": run.id, "status": status, "error": run.error, "finalized": run.finalized,
        "alert": run.provider.alert, "mode": run.brain.name, "events": list(run.events),
        "usage": {**run.brain.usage.as_dict(), "tool_calls": {a: len(c) for a, c in run.tool_calls.items()}},
        "evidence": [dict(run.toolbox.evidence[i]) for i in sorted(cited) if i in run.toolbox.evidence],
        **{k: state.get(k) for k in keys},
    }
