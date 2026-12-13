"""Jaeger v3 API(OTLP JSON)에서 스팬을 가져와 정규화한다."""
from common import JAEGER, http_json, iso

DEPTH = 500
KINDS = {1: "internal", 2: "server", 3: "client", 4: "producer", 5: "consumer"}


def _value(v):
    if "stringValue" in v:
        return v["stringValue"]
    if "intValue" in v:
        return int(v["intValue"])
    if "arrayValue" in v:
        return [_value(x) for x in v["arrayValue"].get("values", [])]
    return next(iter(v.values()), None)


def _attrs(items):
    return {a["key"]: _value(a["value"]) for a in items or []}


def _query(service, start, end):
    params = {
        "query.service_name": service,
        "query.start_time_min": iso(start),
        "query.start_time_max": iso(end),
        "query.search_depth": DEPTH,
    }
    try:
        return http_json(f"{JAEGER}/api/v3/traces", params=params)["result"].get("resourceSpans", [])
    except OSError as e:
        if getattr(e, "code", None) == 404:  # 해당 구간에 트레이스 없음
            return []
        raise


def _fetch(service, start, end):
    """search_depth 에 걸리면 구간을 반으로 나눠 다시 조회한다."""
    res = _query(service, start, end)
    traces = {s["traceId"] for rs in res for ss in rs["scopeSpans"] for s in ss["spans"]}
    if len(traces) < DEPTH or end - start < 0.5:
        return res
    mid = (start + end) / 2
    return _fetch(service, start, mid) + _fetch(service, mid, end)


def normalize(service, span):
    attrs = _attrs(span.get("attributes"))
    status = span.get("status", {})
    start_ns, end_ns = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
    error = status.get("message")
    events = []
    for e in span.get("events", []):
        ea = _attrs(e.get("attributes"))
        events.append({"name": e.get("name"), "timestamp": iso(int(e["timeUnixNano"]) / 1e9), "attributes": ea})
        error = error or ea.get("exception.message")
    return {
        "id": f"spn:{span['traceId']}:{span['spanId']}",
        "timestamp": iso(start_ns / 1e9),
        "service": service,
        "source": "jaeger",
        "source_ref": {"trace_id": span["traceId"], "span_id": span["spanId"]},
        "origin": "observed",
        "trace_id": span["traceId"],
        "span_id": span["spanId"],
        "parent_span_id": span.get("parentSpanId") or None,
        "operation": span.get("name"),
        "kind": KINDS.get(span.get("kind")),
        "duration_ms": round((end_ns - start_ns) / 1e6, 3),
        "status": {1: "OK", 2: "ERROR"}.get(status.get("code"), "UNSET"),
        "error": error,
        "attributes": attrs,
        "events": events,
    }


def collect(start, end):
    spans = {}
    services = http_json(f"{JAEGER}/api/v3/services")["services"]
    for service in services:
        t = start
        while t < end:
            for rs in _fetch(service, t, min(t + 60, end)):
                name = _attrs(rs["resource"]["attributes"]).get("service.name")
                for ss in rs["scopeSpans"]:
                    for s in ss["spans"]:
                        # 구간 밖에서 시작한 스팬은 제외 (다른 단계 데이터 혼입 방지)
                        if start <= int(s["startTimeUnixNano"]) / 1e9 < end:
                            spans[(s["traceId"], s["spanId"])] = normalize(name, s)
            t += 60
    return sorted(spans.values(), key=lambda r: r["timestamp"])
