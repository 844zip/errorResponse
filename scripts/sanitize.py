"""분석본에서 정답 노출 요소를 제거/치환한다. 원본(data/raw)은 그대로 둔다."""
import json
import re

VERSION = "1"
# masked_fields 는 에이전트가 읽으므로 무엇을 가렸는지 구체적으로 적지 않는다
DROP_SERVICES = {"flagd", "flagd-ui"}
KEY = re.compile(r"feature_?flag|featureflag|flagd|openfeature", re.I)
# 레코드 전체를 버리는 내용: Flag 서비스 호출, Flag UI 접근, Flag 이름 언급
DROP_TEXT = re.compile(
    r"flagd|flagservice|openfeature|feature_?flag|GET /feature|/feature/api|"
    r"productCatalogLockContention|recommendationCacheFailure|paymentUnreachable", re.I)
REPLACE = [
    (re.compile(r"badAddress"), "pay-gw.internal"),
    (re.compile(r"lock contention( scenario| transaction)?", re.I), "transaction lock"),
]


def _replace(value, hits):
    if isinstance(value, str):
        for pattern, repl in REPLACE:
            value, n = pattern.subn(repl, value)
            if n:
                hits.add("text")
        return value
    if isinstance(value, list):
        return [_replace(v, hits) for v in value]
    if isinstance(value, dict):
        return {k: _replace(v, hits) for k, v in value.items()}
    return value


def sanitize(records):
    """(정리된 레코드, 통계)를 돌려준다."""
    out, stats = [], {"dropped": 0, "masked": 0}
    for record in records:
        r = json.loads(json.dumps(record))
        if r.get("service") in DROP_SERVICES:
            stats["dropped"] += 1
            continue
        hits = set()
        attrs = r.get("attributes")
        if isinstance(attrs, dict):
            for key in [k for k in attrs if KEY.search(k)]:
                del attrs[key]
                hits.add("attributes")
        if "events" in r:
            kept = [e for e in r["events"] if not KEY.search(e.get("name") or "")]
            if len(kept) != len(r["events"]):
                hits.add("events")
            r["events"] = kept
        if DROP_TEXT.search(json.dumps(r, ensure_ascii=False)):
            stats["dropped"] += 1
            continue
        r = _replace(r, hits)
        r["masked_fields"] = sorted(hits)
        stats["masked"] += bool(hits)
        out.append(r)
    return out, stats
