# 04. (선택) OpenTelemetry Demo 실행과 데이터 수집

프로그램 실행에는 필요 없습니다. 실측 데이터를 새로 모을 때만 사용합니다.

> Demo 기동과 화면 확인까지는 검증했습니다. **아래 수집 스크립트의 오류 구간과 복구 구간은 끝까지 실행해 본 적이 없습니다.**

## 준비
- Docker 호환 런타임과 Compose v2. macOS 에서는 Colima 를 사용할 수 있습니다.
- Demo 는 이 저장소와 같은 상위 폴더에 받습니다.

```bash
git clone --depth 1 --branch 3.2.0 https://github.com/open-telemetry/opentelemetry-demo.git ../opentelemetry-demo
```

## 실행
`deploy/env.sh` 는 도구를 `$HOME/.incident-tools` 에 직접 내려받아 설치한 환경을 전제로 합니다.
Docker Desktop 등 다른 런타임을 쓴다면 `PATH`, `DOCKER_CONFIG`, `DOCKER_HOST`, `COLIMA_HOME` 줄은 지우고 쓰세요.

```bash
source deploy/env.sh
colima start --vm-type vz --cpu 4 --memory 6 --disk 60   # Colima 사용 시
dc up -d --no-build
```

- 웹 http://localhost:8080 · Flag UI http://localhost:8080/feature · Jaeger http://localhost:8080/jaeger/ui/ · Grafana http://localhost:8080/grafana/

## 수집 (약 25분)
```bash
python3 scripts/capture_scenario.py db-lock --id inc-002
```
Flag 를 켜고 끄며 `data/raw/`(Git 제외), `data/snapshots/`, `data/recovery/` 에 저장합니다. 중간에 강제 종료하면 Flag 가 켜진 채 남을 수 있으니 Flag UI 에서 확인하세요.

## 종료
```bash
dc down
colima stop
```

## 알려진 주의 사항
- 정상 상태에서도 챗봇 서비스가 없어 부하 생성기의 `POST /prompt` 가 실패합니다.
- postgresql receiver 의 빈 시각 필드 때문에 OpenSearch 가 DB 이벤트를 버리는 문제는 `deploy/otelcol-config-incident.yml` 로 보정합니다.
