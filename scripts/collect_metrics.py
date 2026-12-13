"""Prometheus range query 결과를 샘플 단위 레코드로 가져온다."""
from common import PROMETHEUS, http_json, iso, short_hash

STEP = 15
SPAN = "traces_span_metrics"
BY_SVC = "service_name"

# (이름, 단위, PromQL)
QUERIES = [
    ("request_rate", "req/s", f"sum by (service_name, span_kind) (rate({SPAN}_calls_total[2m]))"),
    ("error_rate", "errors/s", f'sum by (service_name) (rate({SPAN}_calls_total{{status_code="STATUS_CODE_ERROR"}}[2m]))'),
    ("error_ratio", "ratio", f'sum by (service_name) (rate({SPAN}_calls_total{{status_code="STATUS_CODE_ERROR"}}[2m])) / sum by (service_name) (rate({SPAN}_calls_total[2m]))'),
    ("latency_p50", "ms", f'histogram_quantile(0.50, sum by (service_name, le) (rate({SPAN}_duration_milliseconds_bucket{{span_kind="SPAN_KIND_SERVER"}}[2m])))'),
    ("latency_p95", "ms", f'histogram_quantile(0.95, sum by (service_name, le) (rate({SPAN}_duration_milliseconds_bucket{{span_kind="SPAN_KIND_SERVER"}}[2m])))'),
    ("cpu_utilization", "percent", "container_cpu_utilization_ratio"),
    ("memory_usage", "bytes", "container_memory_usage_total_bytes"),
    ("memory_percent", "percent", "container_memory_percent_ratio"),
    ("memory_limit", "bytes", "container_memory_usage_limit_bytes"),
    ("container_uptime", "s", "container_uptime_seconds"),
    ("network_rx", "bytes/s", "sum by (container_name) (rate(container_network_io_usage_rx_bytes_total[1m]))"),
    ("network_tx", "bytes/s", "sum by (container_name) (rate(container_network_io_usage_tx_bytes_total[1m]))"),
    ("jvm_heap_used", "bytes", 'sum by (service_name) (jvm_memory_used_bytes{jvm_memory_type="heap"})'),
    ("db_operation_p95", "s", "histogram_quantile(0.95, sum by (service_name, db_operation_name, le) (rate(db_client_operation_duration_seconds_bucket[2m])))"),
    ("db_client_connections", "connections", "sum by (service_name, status) (db_sql_connection_open)"),
    ("db_backends", "connections", "sum by (postgresql_database_name) (postgresql_backends)"),
    ("db_commits", "tx/s", "sum by (postgresql_database_name) (rate(postgresql_commits_total[1m]))"),
    ("db_rollbacks", "tx/s", "sum by (postgresql_database_name) (rate(postgresql_rollbacks_total[1m]))"),
    ("db_deadlocks", "count", "sum by (postgresql_database_name) (postgresql_deadlocks_total)"),
]


def collect(start, end):
    records = []
    for name, unit, query in QUERIES:
        res = http_json(f"{PROMETHEUS}/api/v1/query_range",
                        params={"query": query, "start": int(start), "end": int(end), "step": STEP})
        for series in res["data"]["result"]:
            labels = series["metric"]
            labels.pop("__name__", None)
            service = labels.get("service_name") or labels.get("container_name")
            if not service and name.startswith("db_"):
                service = "astronomy-db"
            keep = {k: labels[k] for k in ("span_kind", "db_operation_name", "status", "postgresql_database_name") if k in labels}
            for ts, value in series["values"]:
                if value in ("NaN", "+Inf", "-Inf"):
                    continue
                records.append({
                    "id": f"met:{short_hash(name, service, sorted(keep.items()), ts)}",
                    "timestamp": iso(float(ts)),
                    "service": service,
                    "source": "prometheus",
                    "source_ref": {"query": query, "labels": keep},
                    "origin": "observed",
                    "name": name,
                    "value": float(value),
                    "unit": unit,
                    "labels": keep,
                })
    return records
