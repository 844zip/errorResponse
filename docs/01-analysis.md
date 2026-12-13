# 01. OpenTelemetry Demo 분석

- 조사일: 2026-12-13
- 대상: OpenTelemetry Demo **3.2.0** (커밋 `a099e92`, 2026-12-10)
- 검증 표기: **[소스]** 소스코드 확인 / **[문서]** 공식 문서 확인 / **[미검증]** 실행해야 확인 가능
- 이 문서는 **실행 전 분석**입니다. 이후 Demo 를 기동해 화면, 필드명, DB 차단 정보 필드는 확인했으나 오류 주입은 하지 않았습니다. 최신 상태는 README 를 보세요.

## 1. 실행 환경 요구 사항 (Demo 를 직접 돌릴 때만)

- Docker 런타임과 Compose v2 이상. 프로그램의 Snapshot 모드에는 필요 없습니다.
- minimal 모드 기준 VM 4 CPU / 6GB 에서 25개 컨테이너 기동을 확인했습니다.
- 설치 방식은 `04-scenario1-capture.md` 참고.

## 2. Demo 3.2.0의 구성

- Compose 파일이 계층화됨 [소스]: `compose.yaml`(핵심) + `compose.full.yaml`(Kafka 계열) + `compose.observability.yaml`(Jaeger/Prometheus/OpenSearch/Grafana) + `compose.extras.yaml`.
- 3개 시나리오에는 Kafka가 필요 없으므로 **minimal 모드**(full 제외)를 사용. 공식 문서 기준 RAM 약 3GB(full은 6GB), 디스크 14GB [문서]
- `.env`의 `DEMO_VERSION=latest` → 재현성을 위해 `DEMO_VERSION=3.2.0`으로 고정. 해당 태그의 amd64 이미지 존재 확인(일부 서비스 표본 확인)
- Recommendation 서비스는 **Java**(Spring Boot)

## 3. Feature Flag

정의 파일: `src/flagd/demo.flagd.json` [소스]

| 구분 | Flag |
|---|---|
| MVP | `productCatalogLockContention`, `recommendationCacheFailure`, `paymentUnreachable` (**3개 모두 존재**) |
| 확장 후보 | `adHighCpu`, `valkeyMemoryPressure`, `paymentFailure` (모두 존재) |
| 기타 | `adFailure`, `adManualGc`, `cartFailure`, `productCatalogFailure`, `emailMemoryLeak`, `imageSlowLoad`, `intlShippingSlowdown`, `loadGeneratorFloodHomepage` 등 |
| minimal에서 무의미 | `kafkaConsumerDead`, `kafkaQueueProblems` |

DB 커넥션 고갈, 디스크 용량 초과에 해당하는 Flag는 **없습니다.** 구현하지 않습니다.

## 4. 시나리오별 실제 동작과 수집 가능한 데이터

### 4.1 DB 락 경합 — `productCatalogLockContention`

**동작 [소스]** (`src/product-catalog/main.go`)
- Product Catalog 서비스 **자신이** 10초 주기로 Flag를 확인하고, 켜져 있으면 `LOCK TABLE catalog.products IN ACCESS EXCLUSIVE MODE`를 **30초** 유지
- 30초 차단 → 0~10초 해제가 반복되는 주기적 패턴
- 1초를 넘긴 쿼리는 완료 후 WARN `slow query on catalog.products: ...`
- 락을 잡을 때 INFO `holding lock on catalog.products` (속성 `demo.product.lock_duration_ms`)

| 종류 | 예상 데이터 [미검증] |
|---|---|
| Logs | slow query WARN, 락 보유 INFO, Recommendation의 카탈로그 호출 타임아웃(2초 deadline [소스]) |
| Traces | Product Catalog의 긴 DB 스팬(`otelsql` 계측), 상위 서비스의 지연·오류 |
| Metrics | 스팬 기반 호출 수·오류율·지연, `postgresql_*` |
| DB 이벤트 | Collector PostgreSQL receiver의 `db.server.query_sample`(대기 이벤트 포함 예상) → OpenSearch 로그로 적재 |

**주의**
- 주 증상은 **지연**일 가능성이 큼. Product Catalog 자체 오류율은 거의 안 오를 수 있음
- PostgreSQL 서버 로그는 수집 경로가 없음. "DB 로그"는 receiver 이벤트만 해당
- 락 개수 지표(`postgresql.database.locks`)는 기본 비활성. 필요하면 `otelcol-config-extras.yml`에서 활성화 검토
- 커넥션 풀 상한 설정이 없어 2차 증상(연결 수 급증)이 생길 수 있음

**복구:** Flag OFF(락 유발 작업 중지). 잔여 락은 최대 30초 내 해제. 재시작만 하면 재발.

### 4.2 메모리 누수 — `recommendationCacheFailure`

**동작 [소스]** (`RecommendationService.java`)
- 약 50% 확률로 cache miss → 카탈로그 전체 + 캐시의 1/4을 다시 캐시에 추가(**지수 증가**)
- JVM `-Xmx300m -XX:+ExitOnOutOfMemoryError`, 컨테이너 500MB, `restart: unless-stopped` → **OOM 종료와 재시작 반복이 예상됨** [미검증]
- Flag를 꺼도 이미 쌓인 캐시 객체는 참조가 남음 → **재시작해야 메모리 회수**

| 종류 | 예상 데이터 [미검증] |
|---|---|
| Logs | `get_product_list: cache miss / cache hit`, 재시작 시 JVM 기동 로그, OOM 메시지(표준출력이라 OpenSearch에 안 들어올 수 있음) |
| Traces | `get_product_list` 스팬의 `demo.product.count`(캐시 크기가 그대로 드러남), `demo.recommendation.cache_hit`, 지연 증가 |
| Metrics | `jvm_memory_*`, `container_memory_*`, `container_uptime_*`(재시작), CPU, 응답 시간 |

**복구:** Flag OFF **그리고** Recommendation 재시작. 재시작만 하면 재발.

### 4.3 결제 연결 실패 — `paymentUnreachable`

**동작 [소스]** (`src/checkout/main.go`)
- **Checkout이** `payment:50051` 대신 `badAddress:50051`로 연결. **Payment 서비스는 정상**
- 이 연결에 쓰는 gRPC 클라이언트에는 OTel 계측이 없어 Charge 클라이언트 스팬이 남지 않을 가능성이 큼 [미검증]
- ERROR 로그 `failed to charge card: ...`의 `server.address` 속성은 실제 시도 주소가 아니라 **설정값(`payment:50051`)** → 자연스러운 함정

| 종류 | 예상 데이터 [미검증] |
|---|---|
| Logs | Checkout ERROR(gRPC `Unavailable`, 이름 해석 실패 추정), Payment 요청 로그 소멸 |
| Traces | `PlaceOrder` 오류 스팬, Payment 하위 스팬 없음 |
| Metrics | Checkout 오류율 상승, Payment 호출 수 0으로 감소 |
| 네트워크 | DNS/연결 지표 **없음**. 컨테이너 송수신량만 존재 → "데이터 부족" 처리 |

**기획 수정:** 근본 원인은 "Payment 서비스 장애"가 아니라 **"Checkout이 잘못된(해석 불가) 주소로 Payment를 호출"** 입니다. 정답 복구도 Payment 재시작이 아니라 Checkout의 연결 대상 설정 정정입니다.

## 5. 정답 노출 요소와 마스킹

| 노출 요소 | 처리 |
|---|---|
| OpenFeature TracesHook의 스팬 이벤트(`feature_flag.*`) — product-catalog, checkout, recommendation [소스] | 이벤트 제거 |
| 스팬 속성 `demo.feature_flag.recommendation_cache` [소스] | 속성 제거 |
| `flagd`, `flagd-ui`의 로그·트레이스·메트릭, flagd 호출 스팬 | 레코드 제거 |
| `... lock contention ...` 문구(락 실패 시 에러 로그) [소스] | 문구 치환 |
| 문자열 `badAddress` | 중립 호스트명(예: `pay-gw.internal`)으로 일관 치환 |

`holding lock on catalog.products`, `cache miss`는 실제 운영에서도 볼 수 있는 관측 정보이므로 **유지**를 권장합니다. 정답이 쉬워지는 편이므로 평가 때 해당 로그를 뺀 "어려움" 변형을 추가할 수 있습니다.

마스킹은 원본(`data/raw/`)에서 분석본(`data/snapshots/`)을 만드는 단계에서 적용하고, 적용 규칙과 건수를 메타데이터에 남깁니다.

## 6. 데이터 조회 방법

포트: 기본 설정에서는 OpenSearch 9200, Jaeger 16686이 **임의의 호스트 포트**로 열립니다 [소스]. `deploy/compose.incident.yaml`로 고정합니다. 아래 명령은 모두 [미검증]입니다.

### OpenSearch — `http://localhost:9200`
인덱스 `otel-logs-yyyy-MM-dd`, 시간 필드 `observedTimestamp`, 레벨 `severity.text`, 본문 `body` [소스]

```bash
curl -s 'localhost:9200/otel-logs-*/_mapping'          # 실제 필드명 확인이 최우선
curl -s 'localhost:9200/otel-logs-*/_search' -H 'Content-Type: application/json' -d '{
  "size": 20,
  "sort": [{"observedTimestamp": "asc"}],
  "query": {"bool": {"filter": [
    {"match_phrase": {"resource.service.name": "checkout"}},
    {"range": {"observedTimestamp": {"gte": "now-15m"}}}
  ]}}
}'
```
대량 추출은 `search_after`로 페이지 처리합니다.

### Prometheus — `http://localhost:9090`
```bash
curl -s localhost:9090/api/v1/label/__name__/values    # 메트릭 이름 확정
curl -sG localhost:9090/api/v1/query_range \
  --data-urlencode 'query=sum by (service_name,status_code) (rate(traces_span_metrics_calls_total[2m]))' \
  --data-urlencode "start=$(( $(date +%s) - 900 ))" \
  --data-urlencode "end=$(date +%s)" --data-urlencode 'step=30s'
```
- `traces_span_metrics_calls_total`, `traces_span_metrics_duration_milliseconds_*`는 Demo 대시보드에서 사용 중 [소스]
- 앱 메트릭 내보내기 주기가 기본 60초로 보이므로 짧은 현상은 뭉개질 수 있음

### Jaeger — `http://localhost:16686/jaeger/ui`
```bash
curl -s localhost:16686/jaeger/ui/api/services
curl -sG localhost:16686/jaeger/ui/api/traces \
  --data-urlencode service=checkout --data-urlencode lookback=15m --data-urlencode limit=20
```
- `/api/traces`는 UI용 내부 API입니다. 안정 API는 `/api/v3`이며, 3.2.0이 쓰는 Jaeger 2.23에서 두 가지를 확인한 뒤 선택합니다.
- 저장소가 **메모리(최대 25,000 트레이스)** 이므로 수집 구간이 끝나면 바로 내보내야 합니다 [소스]. OpenSearch·Prometheus도 컨테이너를 재생성하면 데이터가 사라질 수 있습니다.
- 서비스 의존 관계는 수집한 스팬의 부모-자식 관계로 직접 계산합니다.

## 7. 기존 기획에서 바뀌어야 하는 부분

| 기획 | 실제 | 변경안 |
|---|---|---|
| 결제 원인 = Payment 연결 불가 | Checkout의 주소 오류, Payment 정상 | 정답·복구 조치 수정 (4.3) |
| DB 락 증상 = 조회 실패 또는 지연 | 주로 주기적 지연 | 지연 기반 판정, 오류율 감소만으로 복구 판단 금지 |
| 복구 = Flag OFF | 누수는 재시작도 필요 | 시나리오별 복구 절차 분리 |
| `get_deployments()` | 배포 이력 데이터 없음 | Tool에서 제외 |
| 네트워크 데이터 분석 | 송수신량만 존재 | 없는 항목은 "데이터 부족" |
| 디스크 지표 | 호스트(Docker VM) 단위만 | 서비스별 디스크 분석 제외 |
| CPU/메모리 | 컨테이너 지표는 Docker 소켓 필요 | Colima에서 수집 확인 필요 |
| DB 지표 | receiver 지표·이벤트만 | 4.1 참고 |
| 함정 데이터 | Demo에 평상시 WARN/오류가 있을 수 있음 [미검증] | baseline에서 확인 후, 부족하면 `synthetic: true`로 추가 |
| 기본 모델 `gpt-4.1-mini` | **2027-01-14 종료 예정** | 아래 참고 |

### 모델 종료 일정
OpenAI [지원 종료 문서](https://developers.openai.com/api/docs/deprecations)에 따르면 `gpt-4.1-mini-2025-04-14`는 2027-01-14에 종료되며 권장 대체 모델은 `gpt-6-luna`입니다(검색 결과로 확인, 페이지 직접 열람은 하지 않음). 별칭 `gpt-4.1-mini`의 종료일은 2차 자료 근거라 확실도가 낮습니다. 과제 발표·평가가 그 이후라면 처음부터 대체 모델로 평가해야 합니다. 대체 모델의 가격·기능은 확인하지 않았습니다.
