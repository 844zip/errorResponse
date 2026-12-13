"""보고서 초안. 근거 ID 가 지어지지 않도록 LLM 이 아닌 코드로 조립한다."""


def build(state, alert, evidence):
    triage = state.get("triage") or {}
    rc = state.get("root_cause") or {}
    uncertain = state.get("uncertain", False)

    def cite(rid):
        e = evidence.get(rid)
        return f"- `{rid}` ({e['service']}, {e['timestamp']}) {e['text']}" if e else f"- `{rid}`"

    lines = [
        f"# 오류 대응 보고서 (초안): {alert['title']}", "",
        "> 사용자 검토 전 초안입니다. 복구 조치는 모두 **시뮬레이션**입니다.",
        f"> 데이터 출처: {alert.get('provenance', '')}", "",
        "## 1. 개요", alert["summary"], "",
        "## 2. 심각도 / 영향 범위",
        f"- 심각도: {triage.get('severity', '-')}",
        f"- 영향 서비스: {', '.join(triage.get('affected_services', [])) or '-'}",
        f"- 영향: {rc.get('impact') or triage.get('scope', '-')}", "",
        "## 3. 타임라인",
    ]
    timeline = sorted(rc.get("timeline", []), key=lambda t: t["time"])
    lines += [f"- {t['time']}: {t['description']} (`{t['evidence_id']}`)" for t in timeline] or ["- 기록 없음"]
    lines += ["", "## 4. 근본 원인"]
    if uncertain or not rc:
        lines.append(f"**원인 불확실.** {rc.get('statement', '')} {state.get('missing', '')}".strip())
    else:
        lines.append(f"{rc['statement']} (원인 서비스: {rc['root_service']}, 확신도 {rc['confidence']:.0%})")
    lines += ["", "## 5. 근거 기록"] + ([cite(i) for i in rc.get("evidence_ids", [])] or ["- 없음"])
    lines += ["", "## 6. 기각한 후보 / 반대 근거"]
    lines += [f"- {h}" for h in rc.get("rejected_hypotheses", [])]
    lines += [cite(i) for i in rc.get("counter_evidence_ids", [])]
    lines += ["", "## 7. 제안 및 승인된 조치"]
    for h in state.get("history", []):
        decision = "승인" if h["approved"] else "반려"
        lines.append(f"- [{decision}] {h['action_type']} → {h['target_service']}: {h['method']}")
    if not state.get("history"):
        lines.append("- 제안 없음")
    if state.get("manual"):
        lines.append("- 제안이 두 번 반려되어 **수동 대응**으로 기록")
    lines += ["", "## 8. 복구 검증 결과"]
    v = state.get("verification")
    if v:
        lines.append(f"**{'복구 확인' if v['success'] else '복구 확인 실패'}**")
        lines += [f"- {c['service']} {c['metric']}: 장애 {c['incident']} → 조치 후 {c['after']} {c['unit']} "
                  f"({'정상화' if c['recovered'] else '미해소'})" for c in v["checks"]]
        lines.append(f"- ERROR 로그: 장애 {v['error_logs']['incident']}건 → 조치 후 {v['error_logs']['after']}건")
    else:
        lines.append("- 복구를 실행하지 않음")
    lines += ["", "## 9. 재발 방지 대책"]
    lines += [f"- {p}" for p in (state.get("proposal") or {}).get("prevention", [])] or ["- 원인 확인 후 작성"]
    return "\n".join(lines) + "\n"
