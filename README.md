# 오류 대응 프로젝트 (Incident Commander)

오류 알림을 LangGraph 멀티 에이전트가 조사해 근본 원인을 분석하고, 사용자 승인 후 복구를 **시뮬레이션**한 뒤 보고서 초안을 만드는 초기 MVP입니다. 실제 서버를 변경하는 기능은 없습니다.

**Docker 나 OpenTelemetry Demo 없이** 저장소의 JSON 데이터만으로 실행됩니다.

## 실행 방법

필요: Python 3.11 이상(3.15 에서 확인), Node.js 20.19 이상 또는 22.12 이상, (선택) OpenAI API Key

```bash
git clone <저장소 URL>
cd <저장소 폴더>
cp .env.example .env        # OPENAI_API_KEY 입력. 비워 두면 모의 모드
```

터미널 1 (백엔드):

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn backend.main:app --port 8000
```

터미널 2 (프론트엔드):

```bash
cd frontend
npm install
npm run dev
```

브라우저에서 http://localhost:5173 을 열고 왼쪽에서 알림을 선택합니다.

테스트 (API Key 불필요): `python -m pytest -q`

## 흐름

```text
분류(Router) → App/DB/Infra 병렬 조사(ReAct) → 담당자 종합 → 근거 평가(추가 조사 최대 2회)
  → 복구 제안 → 승인 대기(interrupt) → 복구 시뮬레이션 → 검증 → 보고서 초안 → 사용자 확정
```

반려하면 대안 1회, 다시 반려하면 수동 대응으로 기록합니다.

## 시나리오와 데이터 출처

범용 마이크로서비스 환경(`api-gateway`, `account-service`, `report-service`, `search-service`, `notification-service`, `event-producer`/`event-consumer`, `batch-worker`, `app-db`, `smtp-relay`, `kafka`)을 가정합니다.

| ID | 시나리오 | 원인 | 복구 조치 |
|---|---|---|---|
| scn-01 | DB 락 경합 | 배치 작업의 테이블 락 | 배치 작업 중지 |
| scn-02 | 애플리케이션 메모리 누수 | 렌더 캐시 누적, OOM 재시작 | 캐시 끄고 재시작 |
| scn-03 | CPU 사용량 급증 | 배포 후 정규식 처리 폭증 | 배포 되돌리기 |
| scn-04 | 이메일 발송 실패 | SMTP 인증 정보 변경 오류 | 인증 정보 교체 또는 설정 복원 |
| scn-05 | Kafka 메시지 큐 처리 지연 | 소비자 동시성 12 → 1 | 설정 복원 또는 소비자 확장 |

**모든 데이터(정상·오류·복구)는 합성(synthetic)이며 실측이 아닙니다.** 이 결과로 실제 환경의 정확도를 주장할 수 없습니다. 생성 코드는 `scripts/make_demo_data.py`이고, 레코드 형식은 `scripts/collect_*.py`의 수집 형식과 호환됩니다.

## 구현된 기능
- LangGraph 워크플로우 전체, 에이전트별 Tool 호출 5회 제한, LLM 호출 수·비용 상한
- 조회 Tool(로그, Trace, 지표, 메시지 큐, 최근 배포·설정 변경)과 근거 ID 검증
- 승인 전 복구 데이터 접근 차단, 검증된 조치일 때만 복구 데이터 사용
- FastAPI, React 화면, Markdown 보고서 내려받기
- 규칙 기반 모의 모드, pytest 9개 (모의 모드 기준)

## 미구현 / 미검증
- **실제 LLM은 scn-05 만 현재 버전에서 확인**했습니다(원인 서비스·복구 성공, 분류 라벨은 `message_backlog` 대신 `deployment_regression`). scn-01~04 는 모의 모드로만 확인
- 평가 스크립트(15회 반복, 정답률 측정) 없음. 정답 파일은 `evaluation/ground_truth/` 에 있음
- 실제 환경에서 수집한 오류 데이터 없음
- Live 모드는 OpenTelemetry Demo 전용이며 실행해 보지 않음 (위 시나리오와 서비스 구성이 다름)
- 실행 기록은 메모리에만 있어 백엔드를 재시작하면 사라짐
- 로그인·권한 없음. **로컬에서만 실행**하고 외부에 공개하지 마세요
- 모의 모드는 AI 가 아니라 5개 시나리오에 맞춘 고정 규칙입니다

## 보안

- API Key 는 `.env` 에만 둡니다(Git 제외). 채팅, 이슈, 커밋에 붙여넣지 마세요.
- OpenAI 모드에서는 저장소의 텔레메트리 요약이 OpenAI API 로 전송됩니다.

## 구조

```text
backend/     FastAPI, LangGraph, Tool, Provider
frontend/    React (Vite)
data/        scenarios/(조사용), recovery/(승인 후 전용)
evaluation/  정답 데이터 (에이전트가 읽지 않음)
scripts/     합성 데이터 생성, (선택) Demo 수집
deploy/      (선택) Demo 실행 설정
docs/        초기 계획 문서 (OpenTelemetry Demo 기준, 현재 시나리오와 다름)
```
