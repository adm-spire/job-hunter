"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { apiBase, apiJson, uiToken, wsBase } from "../lib/api";

type RunSummary = {
  id: string;
  status: string;
  dry_run: boolean;
  yes: boolean;
  prompt: string;
  model: string;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  total_input_tokens: number;
  total_output_tokens: number;
  total_tokens: number;
  cost_usd: number;
};

type RunEvent = { seq: number; type: string; payload: any; created_at?: string };
type ActionRequest = { name: string; args: any; description?: string };
type PendingApproval = { request_id: string; actions: ActionRequest[] };
type RunnerStatus = { connected: boolean; active_run_id: string | null; token: string };

function statusColor(status: string): string {
  if (status === "completed") return "green";
  if (status === "failed" || status === "cancelled") return "red";
  if (status === "running") return "yellow";
  return "";
}

function answeredKey(runId: string, requestId: string) {
  return `jh-answered-${runId}-${requestId}`;
}

export default function RunPanel() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runner, setRunner] = useState<RunnerStatus | null>(null);
  const [runnerConnected, setRunnerConnected] = useState(false);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const selectedRef = useRef<string | null>(null);
  const [run, setRun] = useState<RunSummary | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [pending, setPending] = useState<PendingApproval | null>(null);
  const [decisions, setDecisions] = useState<Record<number, any>>({});
  const [editIdx, setEditIdx] = useState<number | null>(null);
  const [editText, setEditText] = useState("");
  const [userAnswers, setUserAnswers] = useState<Record<number, string>>({});
  const [dryRun, setDryRun] = useState(false);
  const [autoApprove, setAutoApprove] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    selectedRef.current = selectedRunId;
  }, [selectedRunId]);

  const refreshRuns = useCallback(async () => {
    try {
      setRuns(await apiJson<RunSummary[]>("/api/runs"));
    } catch (e: any) {
      setError(e.message || String(e));
    }
  }, []);

  const refreshRunner = useCallback(async () => {
    try {
      const status = await apiJson<RunnerStatus>("/api/runner/status");
      setRunner(status);
      setRunnerConnected(status.connected);
    } catch (e: any) {
      setError(e.message || String(e));
    }
  }, []);

  const applyApproval = useCallback((event: any, runId: string) => {
    const requestId = String(event.request_id || "");
    if (!requestId) return;
    try {
      if (sessionStorage.getItem(answeredKey(runId, requestId))) return;
    } catch {
      // ignore storage errors
    }
    setPending({ request_id: requestId, actions: event.actions || [] });
    setDecisions({});
    setEditIdx(null);
    setEditText("");
    setUserAnswers({});
  }, []);

  const loadRun = useCallback(
    async (runId: string) => {
      try {
        const detail = await apiJson<{ run: RunSummary; events: RunEvent[] }>(`/api/runs/${runId}`);
        setRun(detail.run);
        setEvents(detail.events || []);
        setPending(null);
        setDecisions({});
        setEditIdx(null);
        const last = [...(detail.events || [])].reverse()[0];
        if (last && last.type === "approval_request" && detail.run.status === "running") {
          applyApproval(last.payload, runId);
        }
      } catch (e: any) {
        setError(e.message || String(e));
      }
    },
    [applyApproval]
  );

  const selectRun = useCallback(
    async (runId: string) => {
      setSelectedRunId(runId);
      await loadRun(runId);
    },
    [loadRun]
  );

  useEffect(() => {
    refreshRuns();
    refreshRunner();
    const token = uiToken();
    const wsUrl = `${wsBase()}/ws/ui${token ? `?token=${encodeURIComponent(token)}` : ""}`;
    let ws: WebSocket | null = null;
    let closed = false;
    const connect = () => {
      ws = new WebSocket(wsUrl);
      ws.onmessage = (ev) => {
        let msg: any;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (msg.type === "hello") {
          setRunnerConnected(!!msg.runner_connected);
          if (msg.active_run_id) {
            const activeId = String(msg.active_run_id);
            if (!selectedRef.current) selectRun(activeId);
          }
          refreshRuns();
        } else if (msg.type === "runner_status") {
          setRunnerConnected(!!msg.connected);
          setRunner((prev) => (prev ? { ...prev, connected: !!msg.connected, active_run_id: msg.active_run_id } : prev));
          if (msg.active_run_id && !selectedRef.current) selectRun(String(msg.active_run_id));
        } else if (msg.type === "run_update") {
          const updated: RunSummary = msg.run;
          setRuns((prev) => {
            const others = prev.filter((r) => r.id !== updated.id);
            return [updated, ...others].sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
          });
          if (selectedRef.current === updated.id) setRun(updated);
        } else if (msg.type === "run_event") {
          if (String(msg.run_id) !== selectedRef.current) return;
          const eventPayload = msg.event || {};
          const item: RunEvent = { seq: msg.seq, type: eventPayload.type || "", payload: eventPayload };
          setEvents((prev) => {
            if (prev.some((e) => e.seq === item.seq)) return prev;
            return [...prev, item].sort((a, b) => a.seq - b.seq);
          });
          if (item.type === "approval_request") applyApproval(eventPayload, String(msg.run_id));
        }
      };
      ws.onclose = () => {
        if (!closed) setTimeout(connect, 2000);
      };
    };
    connect();
    const statusTimer = setInterval(refreshRunner, 4000);
    return () => {
      closed = true;
      clearInterval(statusTimer);
      if (ws) ws.close();
    };
  }, [applyApproval, refreshRunner, refreshRuns, selectRun]);

  const submitDecision = async (index: number, decision: any) => {
    if (!pending || !selectedRunId) return;
    const next = { ...decisions, [index]: decision };
    setDecisions(next);
    if (!pending.actions.every((_, i) => next[i])) {
      setMessage(`Decision recorded for action ${index + 1}; decide the remaining action(s).`);
      return;
    }
    const list = pending.actions.map((_, i) => next[i]);
    try {
      setBusy(true);
      await apiJson(`/api/runs/${selectedRunId}/decisions`, {
        method: "POST",
        body: JSON.stringify({ decisions: list }),
      });
      try {
        sessionStorage.setItem(answeredKey(selectedRunId, pending.request_id), "1");
      } catch {
        // ignore
      }
      setPending(null);
      setDecisions({});
      setEditIdx(null);
      setMessage("Decisions sent to the agent.");
      setError("");
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  const startRun = async () => {
    try {
      setBusy(true);
      setError("");
      setMessage("");
      const created = await apiJson<RunSummary>("/api/runs", {
        method: "POST",
        body: JSON.stringify({ dry_run: dryRun, yes: autoApprove, prompt }),
      });
      await refreshRuns();
      await selectRun(created.id);
      setMessage("Run queued. Approve tool calls below as the agent explores and fills the page.");
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  const cancelSelected = async () => {
    if (!selectedRunId) return;
    try {
      await apiJson(`/api/runs/${selectedRunId}/cancel`, { method: "POST" });
    } catch (e: any) {
      setError(e.message || String(e));
    }
  };

  const copyCommand = async () => {
    const token = runner?.token || "<runner-token>";
    const cmd = `uv run jobhunter connect --server ${apiBase()} --token ${token}`;
    try {
      await navigator.clipboard.writeText(cmd);
      setMessage("Connect command copied to clipboard.");
    } catch {
      setMessage(cmd);
    }
  };

  const renderAction = (action: ActionRequest, idx: number) => {
    const decided = decisions[idx];
    if (action.name === "ask_user") {
      return (
        <div className="card" key={idx}>
          <div className="row between">
            <strong>Agent question</strong>
            <span className="badge">{decided ? "answered" : "waiting for you"}</span>
          </div>
          <pre>{action.args?.question || JSON.stringify(action.args, null, 2)}</pre>
          <textarea
            rows={3}
            placeholder="Your answer (blank = leave for manual entry)"
            value={userAnswers[idx] || ""}
            onChange={(e) => setUserAnswers({ ...userAnswers, [idx]: e.target.value })}
          />
          <div className="spacer" />
          <button
            className="btn primary"
            disabled={busy}
            onClick={() => {
              const answer = (userAnswers[idx] || "").trim() || "(no answer; leave this field for manual entry)";
              submitDecision(idx, { type: "respond", message: answer });
            }}
          >
            Send answer
          </button>
        </div>
      );
    }
    return (
      <div className="card" key={idx}>
        <div className="row between">
          <strong>{action.name}</strong>
          <span className="badge">{decided ? decided.type : "needs approval"}</span>
        </div>
        {editIdx === idx ? (
          <>
            <textarea rows={8} value={editText} onChange={(e) => setEditText(e.target.value)} />
            <div className="row" style={{ marginTop: 8 }}>
              <button
                className="btn primary"
                disabled={busy}
                onClick={() => {
                  try {
                    const parsed = JSON.parse(editText);
                    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
                      throw new Error("Arguments must be a JSON object");
                    }
                    submitDecision(idx, {
                      type: "edit",
                      edited_action: { name: action.name, args: parsed },
                    });
                  } catch (e: any) {
                    setError(e.message || "Invalid JSON");
                  }
                }}
              >
                Save edit decision
              </button>
              <button className="btn" onClick={() => setEditIdx(null)}>Cancel edit</button>
            </div>
          </>
        ) : (
          <>
            <pre>{JSON.stringify(action.args ?? {}, null, 2)}</pre>
            <div className="row">
              <button className="btn success" disabled={busy} onClick={() => submitDecision(idx, { type: "approve" })}>Approve</button>
              <button className="btn danger" disabled={busy} onClick={() => submitDecision(idx, { type: "reject", message: "User rejected the tool call." })}>Reject</button>
              <button
                className="btn"
                disabled={busy}
                onClick={() => {
                  setEditIdx(idx);
                  setEditText(JSON.stringify(action.args ?? {}, null, 2));
                }}
              >
                Edit JSON args
              </button>
            </div>
          </>
        )}
      </div>
    );
  };

  const renderEvent = (event: RunEvent) => {
    const p = event.payload || {};
    if (event.type === "assistant_message") {
      return <div className="event" key={event.seq}><div className="etype">assistant</div><div style={{ whiteSpace: "pre-wrap" }}>{p.text}</div></div>;
    }
    if (event.type === "tool_result") {
      return (
        <details className="event tool" key={event.seq}>
          <summary>Tool result: {p.name} ({p.status || "success"})</summary>
          <pre>{p.content}</pre>
        </details>
      );
    }
    if (event.type === "approval_request") {
      const names = (p.actions || []).map((a: ActionRequest) => a.name).join(", ");
      return <div className="event" key={event.seq}><div className="etype">approval requested</div>{names || "(no actions)"}</div>;
    }
    if (event.type === "run_finished") {
      const failed = p.status && p.status !== "completed";
      return (
        <div className={`event ${failed ? "" : "final"}`} key={event.seq}>
          <div className="etype">run {p.status || "finished"}</div>
          <div style={{ whiteSpace: "pre-wrap" }}>{p.final_text || p.error || ""}</div>
        </div>
      );
    }
    return <div className="event" key={event.seq}><div className="etype">{event.type}</div><pre>{JSON.stringify(p, null, 2)}</pre></div>;
  };

  const connectCommand = `uv run jobhunter connect --server ${apiBase()} --token ${runner?.token || "<runner-token>"}`;

  return (
    <div>
      {error && <div className="panel error">{error}</div>}
      {message && <div className="panel ok">{message}</div>}

      <div className="panel">
        <div className="row between">
          <h2>Local browser runner</h2>
          <span className={`badge ${runnerConnected ? "green" : "red"}`}>{runnerConnected ? "connected" : "offline"}</span>
        </div>
        <p className="muted">
          The browser and Playwright MCP run on your own PC; the runner connects outbound to this backend. Keep your
          application tab open in Chrome/Edge with the Playwright Extension installed.
        </p>
        <div className="row">
          <span className="badge">runner token {runner?.token ? runner.token.slice(0, 8) + "…" : "loading…"}</span>
          <button className="btn small" onClick={copyCommand}>Copy full connect command</button>
          {runner?.token && (
            <button className="btn small" onClick={() => setMessage(connectCommand)}>Show command</button>
          )}
        </div>
        {!runnerConnected && (
          <pre style={{ marginTop: 10 }}>{connectCommand}</pre>
        )}
      </div>

      <div className="panel">
        <h2>Start a run</h2>
        <label>Additional instruction (optional)</label>
        <textarea rows={3} value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="e.g. Use the AI Engineer resume; leave the cover letter blank." />
        <div className="row" style={{ marginTop: 10 }}>
          <label style={{ margin: 0 }}><input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} /> Dry run (no page mutations)</label>
          <label style={{ margin: 0 }}><input type="checkbox" checked={autoApprove} onChange={(e) => setAutoApprove(e.target.checked)} /> Auto-approve all mutating tools</label>
          <button className="btn primary" disabled={busy} onClick={startRun}>Start run</button>
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>
          For normal runs, read-only tools run automatically and every mutating/risky tool call pauses above for your
          approval. The human still clicks Next/Submit in the browser.
        </p>
      </div>

      <div className="panel">
        <h2>Runs</h2>
        {runs.length === 0 && <p className="muted">No runs yet.</p>}
        {runs.length > 0 && (
          <table>
            <thead><tr><th>Run</th><th>Status</th><th>Tokens</th><th>Cost</th><th>Started</th></tr></thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} onClick={() => selectRun(r.id)} style={{ cursor: "pointer", background: selectedRunId === r.id ? "#1b2533" : undefined }}>
                  <td className="mono">{r.id.slice(0, 8)} {r.dry_run ? "(dry)" : ""} {r.yes ? "(yes)" : ""}</td>
                  <td><span className={`badge ${statusColor(r.status)}`}>{r.status}</span></td>
                  <td>{r.total_tokens ?? 0}</td>
                  <td>${(r.cost_usd ?? 0).toFixed(4)}</td>
                  <td className="muted">{r.started_at ? new Date(r.started_at).toLocaleString() : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {run && (
        <div className="panel">
          <div className="row between">
            <h2>Run {run.id.slice(0, 8)} <span className={`badge ${statusColor(run.status)}`}>{run.status}</span></h2>
            <div className="row">
              <span className="muted">{run.total_tokens || 0} tokens · ${(run.cost_usd || 0).toFixed(4)}</span>
              {(run.status === "running" || run.status === "queued") && (
                <button className="btn danger small" onClick={cancelSelected}>Cancel run</button>
              )}
            </div>
          </div>

          {run.error && <div className="error">{run.error}</div>}

          {pending && (
            <div style={{ marginBottom: 14 }}>
              <div className="warn" style={{ marginBottom: 8 }}>Action required — decide to continue the agent:</div>
              {pending.actions.map((action, idx) => renderAction(action, idx))}
            </div>
          )}

          <h3>Live events</h3>
          {events.length === 0 && <p className="muted">No events yet. The agent will start when the runner is connected.</p>}
          <div style={{ maxHeight: 620, overflow: "auto" }}>
            {events.map(renderEvent)}
          </div>
        </div>
      )}
    </div>
  );
}
