"""FastAPI. 실행: uvicorn backend.main:app --port 8000  (로컬 전용, 인증 없음)"""
import threading

from fastapi import FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import PlainTextResponse
from langgraph.types import Command
from pydantic import BaseModel

from . import config, graph
from .providers import list_scenarios

app = FastAPI(title="Incident Commander")
# DNS rebinding 방지: 로컬 호스트 이름만 허용
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])


class StartBody(BaseModel):
    scenario_id: str


class DecisionBody(BaseModel):
    approved: bool
    action_id: str


def get_run(run_id):
    run = graph.RUNS.get(run_id)
    if not run:
        raise HTTPException(404, "실행을 찾을 수 없습니다. 서버를 재시작하면 기록이 사라집니다.")
    return run


def start_background(run, payload):
    run.busy = True
    threading.Thread(target=graph.advance, args=(run, payload), daemon=True).start()


@app.get("/api/health")
def health():
    return {"llm_mode": config.llm_mode(), "model": config.OPENAI_MODEL, "data_mode": config.DATA_MODE}


@app.get("/api/scenarios")
def scenarios():
    return list_scenarios()


@app.post("/api/incidents")
def start(body: StartBody):
    try:
        run = graph.create_run(body.scenario_id)
    except KeyError:
        raise HTTPException(404, "알 수 없는 시나리오")
    except OSError:
        raise HTTPException(503, "Live 데이터 백엔드에 연결할 수 없습니다.")
    start_background(run, {"run_id": run.id})
    return {"id": run.id}


@app.get("/api/incidents/{run_id}")
def status(run_id: str):
    return graph.snapshot(get_run(run_id))


@app.post("/api/incidents/{run_id}/decision")
def decide(run_id: str, body: DecisionBody):
    run = get_run(run_id)
    with run.lock:  # 중복 클릭으로 두 번 재개되지 않게
        snap = graph.snapshot(run)
        if snap["status"] != "awaiting_approval" or snap["proposal"]["action_id"] != body.action_id:
            raise HTTPException(409, "승인 대기 중인 조치가 아닙니다.")
        start_background(run, Command(resume={"approved": body.approved}))
    return {"ok": True}


@app.post("/api/incidents/{run_id}/finalize")
def finalize(run_id: str):
    run = get_run(run_id)
    if graph.snapshot(run)["status"] != "completed":
        raise HTTPException(409, "보고서가 아직 없습니다.")
    run.finalized = True
    return {"ok": True}


@app.get("/api/incidents/{run_id}/report.md", response_class=PlainTextResponse)
def report_file(run_id: str):
    snap = graph.snapshot(get_run(run_id))
    if not snap["report"]:
        raise HTTPException(409, "보고서가 아직 없습니다.")
    text = snap["report"]
    if snap["finalized"]:
        text = text.replace("(초안)", "(검토 완료)").replace("> 사용자 검토 전 초안입니다. ", "> ")
    return text
