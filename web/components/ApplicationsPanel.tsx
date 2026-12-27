"use client";

import { useCallback, useEffect, useState } from "react";
import { apiJson } from "../lib/api";

type Application = {
  id: number;
  run_id: string | null;
  company: string;
  role: string;
  url: string;
  status: string;
  notes: string;
  created_at: string | null;
};

export default function ApplicationsPanel() {
  const [items, setItems] = useState<Application[]>([]);
  const [company, setCompany] = useState("");
  const [role, setRole] = useState("");
  const [url, setUrl] = useState("");
  const [status, setStatus] = useState("filled");
  const [notes, setNotes] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setItems(await apiJson<Application[]>("/api/applications"));
      setError("");
    } catch (e: any) {
      setError(e.message || String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const add = async () => {
    if (!company.trim() && !role.trim()) {
      setError("Enter at least company or role.");
      return;
    }
    try {
      await apiJson("/api/applications", {
        method: "POST",
        body: JSON.stringify({ company, role, url, status, notes }),
      });
      setCompany(""); setRole(""); setUrl(""); setNotes(""); setStatus("filled");
      await load();
    } catch (e: any) {
      setError(e.message || String(e));
    }
  };

  return (
    <div>
      {error && <div className="panel error">{error}</div>}
      <div className="panel">
        <h2>Log an application</h2>
        <div className="grid g3">
          <div><label>Company</label><input value={company} onChange={(e) => setCompany(e.target.value)} /></div>
          <div><label>Role</label><input value={role} onChange={(e) => setRole(e.target.value)} /></div>
          <div><label>URL</label><input value={url} onChange={(e) => setUrl(e.target.value)} /></div>
          <div><label>Status</label><input value={status} onChange={(e) => setStatus(e.target.value)} /></div>
          <div><label>Notes</label><input value={notes} onChange={(e) => setNotes(e.target.value)} /></div>
        </div>
        <div className="spacer" />
        <button className="btn primary" onClick={add}>Add application</button>
      </div>
      <div className="panel">
        <h2>Application log</h2>
        {items.length === 0 ? <p className="muted">No applications logged yet.</p> : (
          <table>
            <thead><tr><th>Date</th><th>Company</th><th>Role</th><th>Status</th><th>Notes</th><th>Run</th></tr></thead>
            <tbody>
              {items.map((a) => (
                <tr key={a.id}>
                  <td className="muted">{a.created_at ? new Date(a.created_at).toLocaleDateString() : ""}</td>
                  <td>{a.company}</td>
                  <td>{a.role}</td>
                  <td><span className="badge">{a.status}</span></td>
                  <td>{a.notes}</td>
                  <td className="mono">{a.run_id ? a.run_id.slice(0, 8) : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
