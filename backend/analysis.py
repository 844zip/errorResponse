"""정상 구간 대비 지표 이상 판정 (코드로 계산, LLM 미사용)."""
from collections import defaultdict

# 지표별 최소 증가 폭
FLOORS = {
    "latency_p95": 500, "latency_p50": 500, "error_ratio": 0.05, "error_rate": 0.05, "cpu_utilization": 50,
    "memory_usage": 100e6, "memory_percent": 20, "jvm_heap_used": 80e6, "db_operation_p95": 1,
    "db_client_connections": 5, "db_lock_waiters": 3, "consumer_lag": 1000, "email_retry_queue": 20,
}
# 정상보다 크게 줄면 이상으로 보는 처리량 지표
DROP_METRICS = {"request_rate", "consume_rate", "email_sent_rate"}


def series(records):
    out = defaultdict(list)
    for r in records:
        if r["kind"] == "metric":
            out[(r["service"], r["name"], tuple(sorted((r.get("labels") or {}).items())))].append(r)
    return out


def compare(baseline, current):
    """(service, metric) 별 정상/현재 값과 이상 여부."""
    base = series(baseline)
    rows = []
    for key, points in series(current).items():
        service, name, labels = key
        peak = max(points, key=lambda r: r["value"])
        before = [r["value"] for r in base.get(key, [])]
        base_max = max(before) if before else None
        floor = FLOORS.get(name)
        anomaly = False
        if floor is not None:
            reference = base_max or 0
            anomaly = peak["value"] - reference > floor and peak["value"] > reference * 1.3
        if name in DROP_METRICS and before:
            mean = sum(before) / len(before)
            if mean > 0.05 and peak["value"] < mean * 0.2:
                anomaly, peak = True, points[-1]
        rows.append({
            "service": service, "metric": name, "labels": dict(labels),
            "baseline_max": round(base_max, 4) if base_max is not None else None,
            "incident_max": round(peak["value"], 4), "unit": peak["unit"],
            "anomaly": anomaly, "evidence_id": peak["id"], "timestamp": peak["timestamp"],
        })
    return rows
