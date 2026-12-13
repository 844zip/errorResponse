import { useEffect, useState } from "react";

async function api(path, options) {
  const res = await fetch(
    `/api${path}`,
    options && {
      ...options,
      headers: { "Content-Type": "application/json" },
    },
  );
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(
      body.detail ||
        `서버 오류 (${res.status}). 백엔드가 실행 중인지 확인하세요.`,
    );
  }
  return res.json();
}

const STATUS = {
  running: "분석 중",
  awaiting_approval: "승인 대기",
  completed: "완료",
  failed: "실패",
};

function Card({ title, children, tone }) {
  return (
    <section className={`card ${tone || ""}`}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function Evidence({ ids, all }) {
  const items = (ids || [])
    .map(id => all.find(e => e.id === id))
    .filter(Boolean);
  if (!items.length) return <p className="muted">없음</p>;
  return (
    <ul className="evidence">
      {items.map(e => (
        <li key={e.id}>
          <code>{e.id}</code> <b>{e.service}</b>{" "}
          <span className="muted">{e.timestamp}</span>
          <div>{e.text}</div>
        </li>
      ))}
    </ul>
  );
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [scenarios, setScenarios] = useState([]);
  const [run, setRun] = useState(null);
  const [runId, setRunId] = useState(
    () => window.location.hash.slice(1) || null,
  );
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);

  useEffect(() => {
    Promise.all([api("/health"), api("/scenarios")])
      .then(([h, s]) => {
        setHealth(h);
        setScenarios(s);
      })
      .catch(e => setError(e.message));
  }, []);

  useEffect(() => {
    window.location.hash = runId || "";
  }, [runId]);

  // 분석이 진행 중일 때만 1초마다 상태를 읽는다
  useEffect(() => {
    if (!runId) return;
    let stop = false;
    let timer;
    const poll = async () => {
      try {
        const data = await api(`/incidents/${runId}`);
        if (stop) return;
        setRun(data);
        if (data.status === "running") timer = setTimeout(poll, 1000);
      } catch (e) {
        if (!stop) setError(e.message);
      }
    };
    poll();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [runId, sending]);

  const act = async fn => {
    setError("");
    setSending(true);
    try {
      await fn();
    } catch (e) {
      setError(e.message);
    }
    setSending(false);
  };

  const start = scenario_id =>
    act(async () => {
      setRun(null);
      setRunId(null);
      const { id } = await api("/incidents", {
        method: "POST",
        body: JSON.stringify({ scenario_id }),
      });
      setRunId(id);
    });

  const decide = approved =>
    act(() =>
      api(`/incidents/${runId}/decision`, {
        method: "POST",
        body: JSON.stringify({ approved, action_id: run.proposal.action_id }),
      }),
    );

  const finalize = () =>
    act(() => api(`/incidents/${runId}/finalize`, { method: "POST" }));

  const evidence = run?.evidence || [];
  const rc = run?.root_cause;

  return (
    <div className="layout">
      <aside>
        <h1>오류 대응 프로젝트</h1>
        {health && (
          <p className={`mode ${health.llm_mode}`}>
            {health.llm_mode === "openai"
              ? `AI: ${health.model}`
              : "모의 모드 (AI 아님, 규칙 기반)"}
            <br />
            데이터: {health.data_mode}
          </p>
        )}
        <h3>오류 알림</h3>
        {scenarios.map(s => (
          <button
            key={s.scenario_id}
            className={`scenario ${run?.alert.scenario_id === s.scenario_id ? "active" : ""}`}
            disabled={sending || run?.status === "running"}
            onClick={() => start(s.scenario_id)}
          >
            <b>{s.title}</b>
            <span>{s.summary}</span>
          </button>
        ))}
      </aside>

      <main>
        {error && <div className="card bad">{error}</div>}
        {!run && !error && (
          <p className="muted">왼쪽에서 알림을 선택하면 분석이 시작됩니다.</p>
        )}
        {run && (
          <>
            <header>
              <h2>{run.alert.title}</h2>
              <span className={`badge ${run.status}`}>
                {STATUS[run.status]}
              </span>
              {run.triage && (
                <span className="badge">{run.triage.severity}</span>
              )}
              <p className="muted">출처: {run.alert.provenance}</p>
            </header>
            {run.error && <div className="card bad">{run.error}</div>}

            {run.triage && (
              <Card title="1. 분류 (Router)">
                <p>
                  {run.triage.incident_type} · {run.triage.scope}
                </p>
                <p>영향 서비스: {run.triage.affected_services.join(", ")}</p>
                <p>조사 담당: {run.triage.experts.join(", ")}</p>
              </Card>
            )}

            <Card title="2. 조사 진행 (병렬 ReAct)">
              <ol className="events">
                {run.events.map((e, i) => (
                  <li key={i}>
                    <em>{e.step}</em> {e.message}
                  </li>
                ))}
              </ol>
              <p className="muted">
                Tool 호출{" "}
                {Object.entries(run.usage.tool_calls)
                  .map(([a, n]) => `${a} ${n}`)
                  .join(" · ")}{" "}
                · LLM {run.usage.llm_calls}회 · 토큰{" "}
                {run.usage.input_tokens + run.usage.output_tokens} · $
                {run.usage.cost_usd}
              </p>
            </Card>

            {rc && (
              <Card
                title="3. 근본 원인 (Supervisor / Evaluator)"
                tone={run.uncertain ? "warn" : ""}
              >
                <p>
                  <b>
                    {run.uncertain ? "원인 불확실: " : ""}
                    {rc.statement}
                  </b>
                </p>
                <p className="muted">
                  {rc.category} · {rc.root_service || "-"} · 확신도{" "}
                  {Math.round(rc.confidence * 100)}%
                </p>
                <h3>근거</h3>
                <Evidence ids={rc.evidence_ids} all={evidence} />
                {!!rc.counter_evidence_ids?.length && (
                  <>
                    <h3>반대/무관 근거</h3>
                    <Evidence ids={rc.counter_evidence_ids} all={evidence} />
                  </>
                )}
                {!!rc.rejected_hypotheses?.length && (
                  <>
                    <h3>기각한 후보</h3>
                    <ul>
                      {rc.rejected_hypotheses.map((h, i) => (
                        <li key={i}>{h}</li>
                      ))}
                    </ul>
                  </>
                )}
              </Card>
            )}

            {run.proposal && (
              <Card
                title="4. 복구 제안 (Human-in-the-loop)"
                tone={run.status === "awaiting_approval" ? "warn" : ""}
              >
                <p>
                  <b>{run.proposal.method}</b>
                </p>
                <p>
                  대상: {run.proposal.target_service} · 조치:{" "}
                  {run.proposal.action_type} · 위험도: {run.proposal.risk}
                </p>
                <p>예상 영향: {run.proposal.expected_impact}</p>
                <p>실행 전 확인: {run.proposal.prechecks.join(", ")}</p>
                <p className="muted">판단 근거: {run.proposal.rationale}</p>
                {run.status === "awaiting_approval" && (
                  <div className="actions">
                    <button disabled={sending} onClick={() => decide(true)}>
                      승인 (시뮬레이션 실행)
                    </button>
                    <button
                      disabled={sending}
                      className="secondary"
                      onClick={() => decide(false)}
                    >
                      반려
                    </button>
                  </div>
                )}
              </Card>
            )}

            {run.verification && (
              <Card
                title="5. 복구 검증"
                tone={run.verification.success ? "good" : "bad"}
              >
                <p>
                  <b>
                    {run.verification.success ? "복구 확인" : "복구 확인 실패"}
                  </b>
                </p>
                <table>
                  <thead>
                    <tr>
                      <th>서비스</th>
                      <th>지표</th>
                      <th>장애 시</th>
                      <th>조치 후</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {run.verification.checks.map((c, i) => (
                      <tr key={i}>
                        <td>{c.service}</td>
                        <td>{c.metric}</td>
                        <td>{c.incident}</td>
                        <td>{c.after ?? "-"}</td>
                        <td>{c.recovered ? "정상" : "미해소"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p>
                  ERROR 로그 {run.verification.error_logs.incident} →{" "}
                  {run.verification.error_logs.after}
                </p>
              </Card>
            )}

            {run.report && (
              <Card title="6. 오류 보고서">
                <pre>{run.report}</pre>
                <div className="actions">
                  <button
                    disabled={sending || run.finalized}
                    onClick={finalize}
                  >
                    {run.finalized ? "검토 완료됨" : "검토 완료로 확정"}
                  </button>
                  <a
                    href={`/api/incidents/${run.id}/report.md`}
                    download={`report-${run.id}.md`}
                  >
                    Markdown 내려받기
                  </a>
                </div>
              </Card>
            )}
          </>
        )}
      </main>
    </div>
  );
}
