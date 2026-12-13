"""범용 마이크로서비스 환경의 데모 데이터를 만든다. 모든 레코드는 합성(synthetic)이며 실측이 아니다.

레코드 형식은 scripts/collect_*.py 가 만드는 수집 데이터와 호환된다.
사용: python3 scripts/make_demo_data.py
"""
import json
from datetime import datetime, timedelta, timezone

from common import ROOT, write_jsonl

T0 = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)
BASELINE, INCIDENT, RECOVERY = (0, 240), (300, 900), (960, 1200)  # 초
STEP = 30

SERVICES = ["api-gateway", "account-service", "report-service", "search-service", "notification-service",
            "event-producer", "event-consumer", "batch-worker", "app-db", "smtp-relay", "kafka"]

# 정상 상태 지표: (service, name) -> (값, 단위)
NORMAL = {}
for _i, _s in enumerate(SERVICES):
    NORMAL[(_s, "cpu_utilization")] = (8 + _i % 4 * 3, "percent")
    NORMAL[(_s, "memory_percent")] = (35 + _i % 5 * 4, "percent")
for _s in SERVICES[:7]:
    NORMAL[(_s, "request_rate")] = (5.0, "req/s")
    NORMAL[(_s, "error_ratio")] = (0.002, "ratio")
    NORMAL[(_s, "latency_p95")] = (80, "ms")
NORMAL.update({
    ("report-service", "memory_usage"): (220e6, "bytes"),
    ("report-service", "jvm_heap_used"): (120e6, "bytes"),
    ("report-service", "container_uptime"): (3600, "s"),
    ("account-service", "db_operation_p95"): (0.02, "s"),
    ("account-service", "db_client_connections"): (4, "connections"),
    ("app-db", "db_lock_waiters"): (0, "sessions"),
    ("notification-service", "email_sent_rate"): (2.0, "mails/s"),
    ("notification-service", "email_retry_queue"): (0, "mails"),
    ("event-producer", "produce_rate"): (200, "msg/s"),
    ("event-consumer", "consume_rate"): (200, "msg/s"),
    ("kafka", "consumer_lag"): (40, "msg"),
})

# 정상 호출 경로 (service, operation), 앞이 부모
FLOWS = [
    [("api-gateway", "GET /accounts/{id}"), ("account-service", "AccountService/Get"), ("app-db", "SELECT accounts")],
    [("api-gateway", "GET /reports/{id}"), ("report-service", "ReportService/Render"), ("app-db", "SELECT reports")],
    [("api-gateway", "GET /search"), ("search-service", "SearchService/Query")],
    [("api-gateway", "POST /signup"), ("account-service", "AccountService/Create"),
     ("notification-service", "NotificationService/SendEmail"), ("smtp-relay", "SMTP send")],
    [("api-gateway", "POST /events"), ("event-producer", "publish events"), ("kafka", "append events"),
     ("event-consumer", "process events")],
]


def ts(sec):
    return (T0 + timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Data:
    def __init__(self, prefix):
        self.prefix, self.n, self.rows = prefix, 0, []

    def _id(self):
        self.n += 1
        return f"{self.prefix}-{self.n:04d}"

    def _add(self, kind, rid, sec, service, **fields):
        self.rows.append({"kind": kind, "id": rid, "timestamp": ts(sec), "service": service,
                          "origin": "synthetic", **fields})
        return rid

    def log(self, sec, service, level, message, attributes=None):
        return self._add("log", f"log:syn-{self._id()}", sec, service, level=level, message=message,
                         trace_id=None, attributes=attributes or {})

    def metric(self, service, name, fn, window=INCIDENT):
        unit = NORMAL[(service, name)][1]
        return [self._add("metric", f"met:syn-{self._id()}", sec, service, name=name,
                          value=round(float(fn(i)), 5), unit=unit, labels={})
                for i, sec in enumerate(range(window[0], window[1], STEP))]

    def span(self, sec, service, operation, ms, status="UNSET", error=None, attributes=None,
             parent=None, trace=None):
        sid = self._id()
        trace = trace or f"syn{sid.replace('-', '')}"
        self._add("span", f"spn:{trace}:{sid}", sec, service, trace_id=trace, span_id=sid,
                  parent_span_id=parent, operation=operation, span_kind="server", duration_ms=ms,
                  status=status, error=error, attributes=attributes or {})
        return sid

    def healthy(self, window, replaced=()):
        """정상 배경 데이터. replaced 의 (service, metric) 은 시나리오가 대신 만든다."""
        steady = {"container_uptime", "db_lock_waiters", "email_retry_queue"}
        for (service, name), (value, _) in NORMAL.items():
            if (service, name) not in replaced:
                wiggle = 0 if name in steady else 0.04
                self.metric(service, name, lambda i, v=value, w=wiggle: v * (1 + w * (i % 3 - 1)), window)
        for flow_no, flow in enumerate(FLOWS):
            for k in range(3):
                sec = window[0] + 10 + flow_no * 7 + k * 70
                trace, parent = f"syn{self.prefix}f{flow_no}{k}{window[0]}", None
                for depth, (service, operation) in enumerate(flow):
                    parent = self.span(sec, service, operation, 60 - depth * 12, parent=parent, trace=trace)
        for i, service in enumerate(SERVICES):
            self.log(window[0] + 5 + i * 3, service, "INFO", "health check ok")
        self.log(window[0] + 100, "api-gateway", "WARN", "client closed connection before response")


# ---- 시나리오: 이상 데이터를 만들고 (핵심 근거 id, 무관한 함정 id) 를 돌려준다 ----
def span_id(d):
    return d.rows[-1]["id"]


def db_lock(d):
    key = []
    for t in range(310, 900, 60):
        key.append(d.log(t, "batch-worker", "INFO", "nightly-reconcile job holding exclusive lock on table accounts",
                         {"job.name": "nightly-reconcile"}))
        key.append(d.log(t + 14, "app-db", "WARN", "session blocked waiting for lock on relation accounts", {
            "postgresql.wait_event_type": "Lock", "postgresql.blocking.lock.mode": "AccessExclusiveLock",
            "postgresql.blocking.lock.relation": "accounts", "postgresql.blocking.application": "batch-worker"}))
        d.log(t + 31, "account-service", "ERROR", "query timeout after 30000ms: SELECT * FROM accounts WHERE id = ?")
        d.span(t + 2, "app-db", "SELECT accounts", 30000, "ERROR", "canceling statement due to statement timeout")
        key.append(span_id(d))
        d.span(t + 2, "api-gateway", "GET /accounts/{id}", 30100, "ERROR", "504 upstream timeout")
    key += d.metric("app-db", "db_lock_waiters", lambda i: 18 + i % 4)[2:5]
    d.metric("account-service", "db_operation_p95", lambda i: 28 + i % 3)
    d.metric("account-service", "db_client_connections", lambda i: 30 + i)
    d.metric("account-service", "latency_p95", lambda i: 29000 + i % 3 * 500)
    d.metric("account-service", "error_ratio", lambda i: 0.41 + i % 3 * 0.02)
    d.metric("api-gateway", "latency_p95", lambda i: 29500)
    trap = [d.log(420, "report-service", "WARN", "report template cache miss rate above 20%")]
    return key, trap


def memory_leak(d):
    key = []
    cycle = lambda i: i % 7
    key += d.metric("report-service", "memory_usage", lambda i: 220e6 + cycle(i) * 45e6)[4:7]
    key += d.metric("report-service", "jvm_heap_used", lambda i: 120e6 + cycle(i) * 62e6)[5:7]
    d.metric("report-service", "memory_percent", lambda i: 42 + cycle(i) * 9)
    d.metric("report-service", "container_uptime", lambda i: cycle(i) * 30 + 15)
    d.metric("report-service", "latency_p95", lambda i: 90 + cycle(i) ** 2 * 120)
    d.metric("report-service", "error_ratio", lambda i: 0.3 if cycle(i) in (6, 0) else 0.01)
    for n, t in enumerate(range(315, 900, 40)):
        key.append(d.log(t, "report-service", "INFO", f"render cache entries={(n % 5 + 1) * 180000} evictions=0"))
        d.span(t + 3, "report-service", "ReportService/Render", 200 + n % 5 * 700)
    for t in (500, 710, 885):
        key.append(d.log(t, "report-service", "ERROR", "java.lang.OutOfMemoryError: Java heap space in RenderCache.put"))
        key.append(d.log(t + 8, "report-service", "WARN", "container OOMKilled, restarting"))
    trap = [d.log(450, "search-service", "WARN", "index segment merge took 4s")]
    return key, trap


def cpu_spike(d):
    key = [d.log(302, "search-service", "INFO", "deployment finished: release 2.4.1 (query parser change)")]
    key += d.metric("search-service", "cpu_utilization", lambda i: 385 + i % 3 * 6)[2:6]
    key += d.metric("search-service", "latency_p95", lambda i: 4200 + i % 4 * 300)[2:5]
    d.metric("search-service", "error_ratio", lambda i: 0.08 + i % 2 * 0.02)
    d.metric("api-gateway", "latency_p95", lambda i: 3900 + i % 3 * 200)
    for t in range(318, 900, 45):
        key.append(d.log(t, "search-service", "WARN",
                         "worker threads saturated; regex evaluation in QueryParser exceeded 3000ms"))
        d.span(t + 4, "search-service", "SearchService/Query", 4600, attributes={"code.function": "QueryParser.expand"})
        key.append(span_id(d))
        d.span(t + 4, "api-gateway", "GET /search", 4700)
    trap = [d.log(520, "event-producer", "WARN", "metadata refresh retried once")]
    return key, trap


def email_failure(d):
    key = [d.log(303, "notification-service", "INFO", "configuration reloaded: smtp credential reference changed")]
    error = "535 5.7.8 Authentication credentials invalid"
    for t in range(312, 900, 35):
        key.append(d.log(t, "notification-service", "ERROR", f"email send failed: {error}", {"smtp.status_code": 535}))
        d.span(t, "notification-service", "NotificationService/SendEmail", 310, "ERROR", error)
        key.append(span_id(d))
        key.append(d.log(t + 1, "smtp-relay", "WARN", "authentication rejected for client notification-service"))
    key += d.metric("notification-service", "error_ratio", lambda i: 0.97)[2:4]
    key += d.metric("notification-service", "email_sent_rate", lambda i: 0.0)[2:4]
    d.metric("notification-service", "email_retry_queue", lambda i: 40 + i * 70)
    trap = [d.log(455, "account-service", "WARN", "password hash cost higher than recommended")]
    trap += d.metric("smtp-relay", "memory_percent", lambda i: 49 + i % 2)[5:7]
    return key, trap


def queue_lag(d):
    key = [d.log(305, "event-consumer", "INFO", "configuration applied: consumer concurrency changed from 12 to 1")]
    key += d.metric("kafka", "consumer_lag", lambda i: 2000 + i * 5400)[3:8]
    key += d.metric("event-consumer", "consume_rate", lambda i: 18 + i % 3)[2:5]
    d.metric("event-producer", "produce_rate", lambda i: 200 + i % 3 * 5)
    d.metric("event-consumer", "latency_p95", lambda i: 1200 + i * 90)
    for t in range(320, 900, 50):
        key.append(d.log(t, "event-consumer", "WARN", "processing is behind: single worker, poll interval near limit"))
        d.span(t, "event-consumer", "process events", 55,
               attributes={"messaging.consumer.concurrency": 1, "messaging.queue_time_ms": (t - 305) * 900})
        key.append(span_id(d))
    trap = [d.log(430, "kafka", "INFO", "log segment rolled for topic events")]
    trap += d.metric("kafka", "cpu_utilization", lambda i: 38 if i == 5 else 11)[5:6]
    return key, trap


# (함수, 제목, 증상, category, 원인 서비스, 검증된 조치들, 키워드)
SCENARIOS = {
    "scn-01": (db_lock, "DB 락 경합", "계정 조회 API 가 느려지고 시간 초과가 발생합니다.",
               "db_lock", "batch-worker", ["stop_blocking_job"], ["lock", "락", "잠금"]),
    "scn-02": (memory_leak, "애플리케이션 메모리 누수", "보고서 서비스가 점점 느려지다가 재시작을 반복합니다.",
               "memory_leak", "report-service", ["disable_cache_and_restart"], ["memory", "메모리", "cache", "캐시"]),
    "scn-03": (cpu_spike, "CPU 사용량 급증", "검색 API 응답이 느려지고 일부 요청이 실패합니다.",
               "cpu_saturation", "search-service", ["rollback_release"], ["cpu", "regex", "정규식"]),
    "scn-04": (email_failure, "이메일 발송 실패", "가입 확인 메일이 도착하지 않는다는 문의가 늘고 있습니다.",
               "authentication_failure", "notification-service", ["update_credentials", "rollback_config"],
               ["authentication", "인증", "credential", "자격"]),
    "scn-05": (queue_lag, "Kafka 메시지 큐 처리 지연", "이벤트 처리 결과가 화면에 수 분 늦게 반영됩니다.",
               "message_backlog", "event-consumer", ["rollback_config", "scale_resources"],
               ["lag", "지연", "concurrency", "동시"]),
}


def dump(path, rows):
    write_jsonl(path, sorted(rows, key=lambda r: (r["timestamp"], r["id"])))


def main():
    base = Data("base")
    base.healthy(BASELINE)
    dump(ROOT / "data/scenarios/baseline.jsonl", base.rows)
    verified = {}
    for sid, (fn, title, summary, category, service, actions, keywords) in SCENARIOS.items():
        d = Data(sid)
        key, trap = fn(d)
        replaced = {(r["service"], r["name"]) for r in d.rows if r["kind"] == "metric"}
        d.healthy(INCIDENT, replaced)
        dump(ROOT / f"data/scenarios/{sid}/incident.jsonl", d.rows)
        (ROOT / f"data/scenarios/{sid}/alert.json").write_text(json.dumps({
            "scenario_id": sid, "title": title, "summary": summary, "fired_at": ts(360),
            "window": {"incident": [ts(INCIDENT[0]), ts(INCIDENT[1])]},
            "provenance": "합성 데이터 (실측 아님)",
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        after = Data(sid + "r")
        after.healthy(RECOVERY)
        dump(ROOT / f"data/recovery/{sid}.jsonl", after.rows)
        verified[sid] = [{"action_type": a, "target_service": service} for a in actions]
        truth = {"scenario_id": sid, "root_cause_category": category, "root_service": service,
                 "keywords": keywords, "key_evidence_ids": key, "distractor_ids": trap,
                 "accepted_actions": verified[sid], "data_note": "합성 데이터"}
        path = ROOT / f"evaluation/ground_truth/{sid}.json"
        path.write_text(json.dumps(truth, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(sid, title, "incident", len(d.rows), "key", len(key))
    (ROOT / "data/recovery/verified.json").write_text(json.dumps(verified, indent=2) + "\n")
    print("baseline", len(base.rows))


if __name__ == "__main__":
    main()
