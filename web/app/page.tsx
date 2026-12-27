"use client";

import { useState } from "react";
import ProfilePanel from "../components/ProfilePanel";
import RunPanel from "../components/RunPanel";
import UsagePanel from "../components/UsagePanel";
import ApplicationsPanel from "../components/ApplicationsPanel";

type Tab = "run" | "profile" | "usage" | "applications";

export default function HomePage() {
  const [tab, setTab] = useState<Tab>("run");
  const tabs: Array<[Tab, string]> = [
    ["run", "Run"],
    ["profile", "Profile & Resumes"],
    ["usage", "Token Usage"],
    ["applications", "Applications"],
  ];
  return (
    <div className="page">
      <div className="topbar">
        <div>
          <div className="brand">JobHunter</div>
          <div className="muted">Agentic browser autofill — local browser runner + Azure control plane</div>
        </div>
        <div className="tabs">
          {tabs.map(([id, label]) => (
            <button key={id} className={`tab ${tab === id ? "active" : ""}`} onClick={() => setTab(id)}>
              {label}
            </button>
          ))}
        </div>
      </div>
      {tab === "run" && <RunPanel />}
      {tab === "profile" && <ProfilePanel />}
      {tab === "usage" && <UsagePanel />}
      {tab === "applications" && <ApplicationsPanel />}
    </div>
  );
}
