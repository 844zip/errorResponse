"""정상 → 오류 → 복구 순으로 Flag 를 조작하며 3단계 데이터를 수집한다.

사용: python3 scripts/capture_scenario.py db-lock --id inc-001
전제: Demo 가 실행 중이고 워밍업이 끝났을 것 (deploy/env.sh, docs/04).
"""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

import collect_logs
import collect_metrics
import collect_traces
from common import OPENSEARCH, ROOT, http_json, iso, read_jsonl, write_jsonl
from sanitize import DROP_TEXT, VERSION, sanitize

DEMO = Path(os.environ.get("DEMO_DIR", ROOT.parent / "opentelemetry-demo"))
FLAG_FILE = DEMO / "src/flagd/demo.flagd.json"
SCENARIOS = {
    "db-lock": {"flag": "productCatalogLockContention", "onset_log": "holding lock on catalog.products", "restart": []},
    # 아래 두 개는 정의만 있고 아직 실행 검증하지 않음
    "cache-leak": {"flag": "recommendationCacheFailure", "onset_log": "cache miss", "restart": ["recommendation"]},
    "payment-unreachable": {"flag": "paymentUnreachable", "onset_log": "failed to charge card", "restart": []},
}
SOURCES = {"logs": collect_logs, "metrics": collect_metrics, "spans": collect_traces}
INGEST_LAG = 30


def say(msg):
    print(f"[{iso(time.time())}] {msg}", flush=True)


def set_flag(name, variant):
    data = json.loads(FLAG_FILE.read_text())
    data["flags"][name]["defaultVariant"] = variant
    FLAG_FILE.write_text(json.dumps(data, indent=2) + "\n")  # 같은 inode 에 써야 컨테이너에 반영됨


def count_logs(phrase, since):
    body = {"query": {"bool": {"filter": [
        {"match_phrase": {"body": phrase}},
        {"range": {"@timestamp": {"gte": iso(since)}}},
    ]}}}
    return http_json(f"{OPENSEARCH}/otel-logs-*/_count", body=body)["count"]


def collect_phase(incident_id, phase, start, end):
    time.sleep(INGEST_LAG)
    counts = {}
    for kind, module in SOURCES.items():
        records = module.collect(start, end)
        write_jsonl(ROOT / "data/raw" / incident_id / phase / f"{kind}.jsonl", records)
        counts[kind] = len(records)
    say(f"{phase} 원본 수집: {counts}")


def publish(incident_id, windows):
    """raw → 마스킹 → snapshots(baseline, incident) / recovery(복구 후, 분리 저장)."""
    manifest = {"incident_id": incident_id, "demo_version": "3.2.0", "sanitizer_version": VERSION, "phases": {}}
    for phase, (start, end) in windows.items():
        if phase == "recovery":
            target = ROOT / "data/recovery" / incident_id
        else:
            target = ROOT / "data/snapshots" / incident_id / phase
        info = {"start": iso(start), "end": iso(end), "counts": {}}
        for kind in SOURCES:
            clean, stats = sanitize(read_jsonl(ROOT / "data/raw" / incident_id / phase / f"{kind}.jsonl"))
            write_jsonl(target / f"{kind}.jsonl", clean)
            leaks = sum(bool(DROP_TEXT.search(json.dumps(r))) or "badAddress" in json.dumps(r) for r in clean)
            info["counts"][kind] = {"records": len(clean), **stats, "leaks": leaks}
        if phase == "recovery":
            (target / "manifest.json").write_text(json.dumps(info, indent=2))
        else:
            manifest["phases"][phase] = info
    (ROOT / "data/snapshots" / incident_id / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=SCENARIOS)
    ap.add_argument("--id", required=True, help="원인을 드러내지 않는 ID (예: inc-001)")
    ap.add_argument("--baseline", type=int, default=int(os.environ.get("CAPTURE_BASELINE_SECONDS", 300)))
    ap.add_argument("--incident", type=int, default=int(os.environ.get("CAPTURE_INCIDENT_SECONDS", 600)))
    ap.add_argument("--settle", type=int, default=180, help="해제 후 복구 구간 시작까지 대기")
    ap.add_argument("--recovery", type=int, default=int(os.environ.get("CAPTURE_RECOVERY_SECONDS", 300)))
    args = ap.parse_args()
    sc = SCENARIOS[args.scenario]
    truth = ROOT / "evaluation/ground_truth" / f"{args.id}.capture.json"
    if (ROOT / "data/raw" / args.id).exists():
        raise SystemExit(f"data/raw/{args.id} 가 이미 있음. 다른 --id 를 사용하세요.")

    original = FLAG_FILE.read_text()
    if json.loads(original)["flags"][sc["flag"]]["defaultVariant"] != "off":
        raise SystemExit("시작 전에 Flag 가 off 여야 합니다.")
    windows, control = {}, {"scenario": args.scenario, "flag": sc["flag"], "events": []}

    def mark(event):
        control["events"].append({"event": event, "at": iso(time.time())})
        truth.parent.mkdir(parents=True, exist_ok=True)
        truth.write_text(json.dumps(control, indent=2))
        say(event)

    try:
        start = time.time()
        mark("baseline_start")
        time.sleep(args.baseline)
        windows["baseline"] = (start, time.time())
        collect_phase(args.id, "baseline", *windows["baseline"])

        start = time.time()
        set_flag(sc["flag"], "on")
        mark("fault_on")
        while not count_logs(sc["onset_log"], start):
            if time.time() - start > 120:
                raise SystemExit("120초 안에 오류 징후 로그가 없음. Flag 반영을 확인하세요.")
            time.sleep(10)
        mark("onset_observed")
        time.sleep(max(0, start + args.incident - time.time()))
        windows["incident"] = (start, time.time())
        set_flag(sc["flag"], "off")
        mark("fault_off")
        if sc["restart"]:
            subprocess.run(["docker", "restart", *sc["restart"]], check=True)
            mark("restarted:" + ",".join(sc["restart"]))
        collect_phase(args.id, "incident", *windows["incident"])

        time.sleep(max(0, windows["incident"][1] + args.settle - time.time()))
        start = time.time()
        mark("recovery_start")
        time.sleep(args.recovery)
        windows["recovery"] = (start, time.time())
        mark("recovery_end")
        collect_phase(args.id, "recovery", *windows["recovery"])
    finally:
        FLAG_FILE.write_text(original)
        say("Flag 파일 원복")

    print(json.dumps(publish(args.id, windows), indent=2))


if __name__ == "__main__":
    main()
