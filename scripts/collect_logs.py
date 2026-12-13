"""OpenSearch 로그를 정규화된 레코드로 가져온다."""
from common import OPENSEARCH, http_json, iso, short_hash

PAGE = 10000
LEVELS = {"information": "INFO", "warning": "WARN", "informational": "INFO"}


def _search(start, end):
    body = {
        "size": PAGE,
        "sort": [{"@timestamp": "asc"}],
        "query": {"range": {"@timestamp": {"gte": iso(start), "lt": iso(end)}}},
    }
    return http_json(f"{OPENSEARCH}/otel-logs-*/_search", body=body)["hits"]["hits"]


def _fetch(start, end):
    hits = _search(start, end)
    if len(hits) < PAGE:
        return hits
    if end - start < 0.01:
        raise RuntimeError(f"로그가 너무 많아 분할할 수 없음: {iso(start)}")
    mid = (start + end) / 2
    return _fetch(start, mid) + _fetch(mid, end)


def normalize(hit):
    src = hit["_source"]
    resource = src.get("resource", {})
    attrs = dict(src.get("attributes", {}))
    attrs.pop("data_stream", None)
    level = (src.get("severity") or {}).get("text") or None
    if level:
        level = LEVELS.get(level.lower(), level.upper())
    body = src.get("body")
    return {
        "id": f"log:{short_hash(hit['_index'], hit['_id'])}",
        "timestamp": src.get("@timestamp") or src.get("observedTimestamp"),
        "service": resource.get("service.name"),
        "source": "opensearch",
        "source_ref": {"index": hit["_index"], "doc_id": hit["_id"]},
        "origin": "observed",
        "level": level,
        "message": body if isinstance(body, str) or body is None else str(body),
        "trace_id": src.get("traceId") or None,
        "span_id": src.get("spanId") or None,
        "attributes": attrs,
    }


def collect(start, end):
    records = []
    t = start
    while t < end:
        records += [normalize(h) for h in _fetch(t, min(t + 60, end))]
        t += 60
    return records
