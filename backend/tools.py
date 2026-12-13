"""조회 전용 Tool. 모든 결과는 근거 ID 를 포함하며, 조회된 ID 만 근거로 인정한다."""
import re
import threading
from collections import defaultdict

from .analysis import compare

CHANGE = re.compile(r"deploy|release|configuration|config reload|rollout", re.I)

METRIC_GROUPS = {
    "get_error_rate": ["error_ratio", "request_rate"],
    "get_response_time": ["latency_p95"],
    "get_cpu_metrics": ["cpu_utilization"],
    "get_memory_metrics": ["memory_usage", "memory_percent", "jvm_heap_used", "datastore_memory_used",
                           "datastore_maxmemory", "container_uptime"],
    "get_db_metrics": ["db_operation_p95", "db_client_connections", "db_lock_waiters", "db_backends",
                       "db_deadlocks", "db_rollbacks"],
    "get_queue_metrics": ["consumer_lag", "consume_rate", "produce_rate", "email_retry_queue", "email_sent_rate"],
}


class Toolbox:
    def __init__(self, provider):
        self.p = provider
        self.rows = compare(provider.baseline, provider.incident)
        self.evidence = {}
        self._lock = threading.Lock()

    def _cite(self, rid, service, timestamp, text):
        with self._lock:
            self.evidence[rid] = {"id": rid, "service": service, "timestamp": timestamp, "text": text[:400]}
        return rid

    def services(self):
        return sorted({r["service"] for r in self.p.incident if r["service"]})

    def overview(self):
        """Triage 입력: 이상 지표 요약과 서비스별 ERROR/WARN 건수."""
        anomalies = [{k: r[k] for k in ("service", "metric", "baseline_max", "incident_max", "unit")}
                     for r in self.rows if r["anomaly"]]
        counts = defaultdict(int)
        for r in self.p.incident:
            if r["kind"] == "log" and r["level"] in ("ERROR", "WARN"):
                counts[f"{r['service']}:{r['level']}"] += 1
        return {"anomalies": anomalies[:25], "error_warn_logs": dict(counts)}

    def search_logs(self, service: str = "", level: str = "", contains: str = "", limit: int = 8):
        """로그 검색. service, level(ERROR/WARN/INFO), contains(메시지/속성 부분 문자열)로 거른다."""
        groups = defaultdict(list)
        for r in self.p.incident:
            if r["kind"] != "log" or (service and r["service"] != service) or (level and r["level"] != level.upper()):
                continue
            text = f"{r['message']} {r['attributes']}" if r["attributes"] else r["message"]
            if contains and contains.lower() not in text.lower():
                continue
            groups[(r["service"], r["level"], re.sub(r"\d+", "#", r["message"])[:120])].append((r, text))
        if not groups:
            return {"status": "no_match"}
        order = {"ERROR": 0, "WARN": 1}
        ranked = sorted(groups.values(), key=lambda g: (order.get(g[0][0]["level"], 2), -len(g)))
        out = []
        for g in ranked[: max(1, min(limit, 12))]:
            r, text = g[0]
            self._cite(r["id"], r["service"], r["timestamp"], f"[{r['level']}] {text}")
            out.append({"id": r["id"], "service": r["service"], "level": r["level"], "count": len(g),
                        "first": r["timestamp"], "last": g[-1][0]["timestamp"], "text": text[:300]})
        return {"status": "ok", "total_patterns": len(groups), "items": out}

    def get_recent_changes(self, service: str = ""):
        """최근 배포·설정 변경 기록 (로그에서 추출). 원인 후보를 찾을 때 확인한다."""
        hits = [r for r in self.p.incident if r["kind"] == "log" and CHANGE.search(r["message"])
                and (not service or r["service"] == service)]
        if not hits:
            return {"status": "no_match"}
        return {"status": "ok", "items": [
            {"id": self._cite(r["id"], r["service"], r["timestamp"], f"[변경] {r['message']}"),
             "service": r["service"], "time": r["timestamp"], "text": r["message"][:200]} for r in hits[:8]]}

    def search_traces(self, service: str = "", errors_only: bool = False, min_duration_ms: float = 0, limit: int = 8):
        """스팬 검색. 오류만 또는 min_duration_ms 이상만 조회할 수 있다."""
        hits = [r for r in self.p.incident if r["kind"] == "span"
                and (not service or r["service"] == service)
                and (not errors_only or r["status"] == "ERROR")
                and r["duration_ms"] >= min_duration_ms]
        if not hits:
            return {"status": "no_match"}
        groups = defaultdict(list)
        for r in hits:
            groups[(r["service"], r["operation"], r["status"])].append(r)
        ranked = sorted(groups.values(), key=lambda g: (g[0]["status"] != "ERROR", -max(x["duration_ms"] for x in g)))
        out = []
        for g in ranked[: max(1, min(limit, 10))]:
            r = max(g, key=lambda x: x["duration_ms"])
            text = (f"{r['operation']} {r['status']} {r['duration_ms']}ms {r.get('error') or ''} "
                    f"{r['attributes'] if r['origin'] == 'synthetic' else ''}")
            self._cite(r["id"], r["service"], r["timestamp"], text)
            out.append({"id": r["id"], "trace_id": r["trace_id"], "service": r["service"], "count": len(g),
                        "text": text[:250]})
        return {"status": "ok", "total_spans": len(hits), "items": out}

    def get_trace_detail(self, trace_id: str):
        """한 Trace 의 스팬과 부모-자식 관계를 조회한다."""
        spans = [r for r in self.p.incident if r["kind"] == "span" and r["trace_id"] == trace_id][:20]
        if not spans:
            return {"status": "no_match"}
        return {"status": "ok", "items": [
            {"id": self._cite(r["id"], r["service"], r["timestamp"], f"{r['operation']} {r['status']} {r['duration_ms']}ms"),
             "parent": r["parent_span_id"], "span_id": r["span_id"], "service": r["service"],
             "operation": r["operation"], "status": r["status"], "duration_ms": r["duration_ms"],
             "error": r.get("error")} for r in spans]}

    def get_service_dependencies(self, service: str = ""):
        """Trace 의 부모-자식 관계로 계산한 서비스 호출 관계 (정상 구간 기준)."""
        spans = {r["span_id"]: r for r in self.p.baseline if r["kind"] == "span"}
        edges = defaultdict(int)
        for r in spans.values():
            parent = spans.get(r["parent_span_id"])
            if parent and parent["service"] != r["service"]:
                if not service or service in (parent["service"], r["service"]):
                    edges[f"{parent['service']} -> {r['service']}"] += 1
        return {"status": "ok" if edges else "data_unavailable", "edges": dict(edges)}

    def _metrics(self, names, service):
        rows = [r for r in self.rows if r["metric"] in names and (not service or r["service"] == service)]
        if not rows:
            return {"status": "data_unavailable"}
        rows.sort(key=lambda r: (not r["anomaly"], names.index(r["metric"]), str(r["service"])))
        out = []
        for r in rows[:14]:
            text = (f"{r['metric']}{r['labels'] or ''} 정상 최대 {r['baseline_max']} → 장애 구간 "
                    f"{r['incident_max']} {r['unit']}{' (이상)' if r['anomaly'] else ''}")
            self._cite(r["evidence_id"], r["service"], r["timestamp"], text)
            out.append({"id": r["evidence_id"], "service": r["service"], "anomaly": r["anomaly"], "text": text})
        return {"status": "ok", "items": out}

    def get_error_rate(self, service: str = ""):
        """서비스별 오류 비율과 요청량 (정상 대비)."""
        return self._metrics(METRIC_GROUPS["get_error_rate"], service)

    def get_response_time(self, service: str = ""):
        """서비스별 p95 응답 시간 (정상 대비)."""
        return self._metrics(METRIC_GROUPS["get_response_time"], service)

    def get_cpu_metrics(self, service: str = ""):
        """CPU 사용률 % (정상 대비). 100 = 1코어."""
        return self._metrics(METRIC_GROUPS["get_cpu_metrics"], service)

    def get_memory_metrics(self, service: str = ""):
        """컨테이너/JVM/데이터 저장소 메모리와 컨테이너 가동 시간."""
        return self._metrics(METRIC_GROUPS["get_memory_metrics"], service)

    def get_db_metrics(self, service: str = ""):
        """DB 쿼리 시간, 커넥션, 데드락 등."""
        return self._metrics(METRIC_GROUPS["get_db_metrics"], service)

    def get_queue_metrics(self, service: str = ""):
        """메시지 큐 lag, 생산/소비 속도, 메일 발송량과 재시도 큐."""
        return self._metrics(METRIC_GROUPS["get_queue_metrics"], service)

    def get_service_metrics(self, service: str):
        """한 서비스의 모든 지표 요약."""
        names = sorted({r["metric"] for r in self.rows if r["service"] == service})
        return self._metrics(names, service) if names else {"status": "data_unavailable"}


AGENT_TOOLS = {
    "app": ["get_recent_changes", "search_logs", "search_traces", "get_trace_detail", "get_error_rate", "get_response_time",
            "get_service_dependencies", "get_queue_metrics", "get_service_metrics"],
    "db": ["get_recent_changes", "search_logs", "search_traces", "get_trace_detail", "get_db_metrics", "get_service_metrics"],
    "infra": ["get_recent_changes", "get_cpu_metrics", "get_memory_metrics", "get_service_metrics", "get_service_dependencies",
              "search_logs", "get_error_rate", "get_queue_metrics"],
}
