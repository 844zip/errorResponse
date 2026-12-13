# 02. 아키텍처 (설계안, 미구현)

## 1. 전체 구조

```text
[별도 저장소] opentelemetry-demo 3.2.0 ── OpenSearch / Prometheus / Jaeger
                                              │
                                   scripts/ (수집 → 정규화 → 마스킹)
                                              │
              data/raw ──► data/snapshots (baseline, incident)   data/recovery (복구 후)
                                   │                                  │ 승인 후에만
                          providers: Snapshot | Live(추후)      RecoveryProvider
                                   │                                  │
                               tools/ (조회 전용)               복구 시뮬레이션
                                   │                                  │
                        LangGraph workflow ───────────────────────────┘
                                   │
                               FastAPI ── (추후) Frontend

evaluation/ (정답, Flag 제어 기록) ← 에이전트 코드에서 접근 불가
```

## 2. LangGraph 흐름

```text
triage(Router)
  └─ Send ─► app_agent | db_agent | infra_agent   (선택된 것만 병렬, 각자 ReAct)
supervisor  : 타임라인, 원인 후보, 근거·반대 근거
evaluator   : 증거 충분? ── 아니오(추가 조사 < 2) ─► 해당 agent
     │ 예 또는 한도 초과(원인 불확실)
propose_recovery ─► interrupt(승인 대기)
     ├ 승인 ─► simulate ─► verify ─┬ 성공 ─► report(초안)
     │                             └ 실패 ─► 남은 횟수 내 재조사, 없으면 report
     └ 반려 ─► 대안 1회 ─► 재반려 ─► 수동 대응 기록 ─► report
```

- 원인 불확실이면 복구를 제안하지 않고 수동 대응 안내로 report
- checkpointer: 개발·MVP는 SQLite, `thread_id` = 실행 ID
- Tool 호출 한도(에이전트당 전체 5회)는 **State에 누적**하고 Tool 실행 노드에서 코드로 강제 (프롬프트에 맡기지 않음)
- 실행당 LLM 호출 수·비용 상한은 공통 LLM 래퍼에서 검사, 초과 시 원인 불확실로 종료
- 근거 ID는 해당 실행의 Tool 결과에 실제로 나온 ID만 허용 (코드 검증)

## 3. 폴더 구조

```text
errorResolution/
├── backend/
│   ├── agents/       triage, app, db, infra, supervisor, evaluator, reporter
│   ├── workflows/    graph.py, state.py, limits.py
│   ├── tools/        logs.py, metrics.py, traces.py, recovery.py(분리)
│   ├── providers/    base.py, snapshot.py, live.py, recovery.py
│   ├── schemas/      records.py, incident.py, analysis.py, report.py
│   ├── services/     llm.py(사용량·비용), approval.py
│   ├── api/
│   └── main.py
├── scripts/          collect_logs.py, collect_metrics.py, collect_traces.py,
│                     capture_scenario.py, sanitize.py
├── deploy/           compose.incident.yaml
├── data/             raw/(Git 제외), snapshots/, recovery/
├── evaluation/       ground_truth/, runs/, evaluate.py
├── tests/
└── docs/
```

Demo 저장소는 형제 폴더(`../opentelemetry-demo`)에 둡니다. Demo에 대한 변경은 `deploy/`의 override와 Flag 파일 토글뿐입니다.

## 4. 데이터 스키마

모든 시각은 UTC ISO 8601(`2026-12-13T09:00:00.000Z`).

### 공통 필드

| 필드 | 설명 |
|---|---|
| `id` | 근거 ID |
| `timestamp` | UTC |
| `service` | `service.name` |
| `source` | `opensearch` / `prometheus` / `jaeger` |
| `source_ref` | 인덱스+`_id`, PromQL+라벨, traceId+spanId |
| `origin` | `observed` / `synthetic` |
| `masked_fields` | 마스킹·치환한 필드 목록 |

### 종류별 필드

| 종류 | ID 규칙 | 추가 필드 |
|---|---|---|
| Log | `log:<sha1(index,_id) 12자>` | `level`, `message`, `trace_id`, `span_id`, `attributes` |
| Metric | `met:<sha1(name,labels,timestamp) 12자>` | `name`, `value`, `unit`, `labels`, `query` |
| Span | `spn:<trace_id>:<span_id>` | `parent_span_id`, `operation`, `duration_ms`, `status`, `error`, `attributes`, `events` |

`level`, `trace_id` 등 원본에 없는 값은 `null`. 추정해서 채우지 않습니다.

### 스냅샷 배치

```text
data/snapshots/inc-001/{manifest.json, baseline/{logs,metrics,spans}.jsonl, incident/...}
data/recovery/inc-001/{logs,metrics,spans}.jsonl
evaluation/ground_truth/inc-001.json
```

- 폴더명은 `inc-001`처럼 **의미 없는 ID** (파일명으로 원인 노출 방지)
- `manifest.json`: Demo 버전, 구간 시각, 서비스 목록, 소스별 건수, 마스킹 규칙 버전. **원인·Flag 정보 없음**
- Flag 켜고 끈 시각은 `evaluation/`에만 기록

### 분석 결과 (요약)

```text
Alert      { alert_id, fired_at, summary, service?, snapshot_id }
Triage     { onset, type, services[], scope, severity: P1..P4, experts[] }
Finding    { agent, claim, evidence_ids[], counter_evidence_ids[], missing_data[] }
RootCause  { statement, service, confidence, uncertain: bool, rejected[] }
Action     { action_type, target_service, method, impact, risk, prechecks[], evidence_ids[] }
```

심각도는 코드에 기준표를 둡니다. 초안: P1 결제 불가 / P2 핵심 조회 기능 실패·심한 지연 / P3 부가 기능 저하 / P4 영향 미미.

## 5. Provider와 Tool

```python
class ObservabilityProvider(Protocol):
    def logs(self, service, start, end, level=None, contains=None, limit=50): ...
    def metrics(self, service, name, start, end, step_s=30): ...
    def spans(self, service, start, end, status=None, min_duration_ms=None, limit=20): ...
    def trace(self, trace_id): ...
```

| Tool | 담당 | 비고 |
|---|---|---|
| `search_logs` | App, DB, Infra | 원문 일부 + 총 건수 + 동일 패턴 집계 |
| `search_traces`, `get_trace_detail` | App, DB | |
| `get_service_dependencies` | App, Infra | 스팬에서 계산 |
| `get_error_rate`, `get_response_time` | App, Infra | span metrics |
| `get_cpu_metrics`, `get_memory_metrics` | Infra, App | 컨테이너, JVM |
| `get_db_metrics` | DB | postgresql 지표·이벤트 |
| `get_service_metrics` | 전체 | 서비스의 사용 가능 지표 목록과 요약 |
| ~~`get_deployments`~~ | — | 데이터 없음, 제외 |

- 모든 Tool은 baseline 대비 비교가 가능해야 함
- 반환 상태를 `ok` / `no_match` / `data_unavailable`로 구분. 뒤의 두 경우를 "정상"으로 해석 금지
- 호출 5회 제한이 있으므로 원시 레코드 나열보다 **집계 + 대표 레코드 ID** 를 반환

## 6. 복구 시뮬레이션

- 조치 카탈로그: `restart_service`, `disable_cache`, `stop_blocking_job`, `fix_endpoint_config`, `rollback_config`, `scale_resources`, `manual`
- `(action_type, target_service)`가 정답 목록의 **검증된 조치**와 일치할 때만 `data/recovery/`를 반환. 그 외에는 "호전 확인 불가"
- 검증 목록은 `RecoveryProvider`만 읽고, 결과 문구에 정답을 드러내지 않음
- 승인 기록(State)이 없으면 `RecoveryProvider`가 예외 발생 (테스트로 고정)
- 복구 데이터는 **실제로 수행해 본 조치**로 수집한 것만 사용
