"use client";

import { useCallback, useEffect, useState } from "react";
import { apiJson } from "../lib/api";

type ResumeMeta = {
  id: string;
  name: string;
  filename: string;
  size: number;
  is_default: boolean;
  tags: string[];
};

function setPath(obj: any, path: (string | number)[], value: any): any {
  const copy = structuredClone(obj);
  let cur = copy;
  for (let i = 0; i < path.length - 1; i++) {
    const key = path[i];
    if (cur[key] === undefined || cur[key] === null) cur[key] = typeof path[i + 1] === "number" ? [] : {};
    cur = cur[key];
  }
  cur[path[path.length - 1]] = value;
  return copy;
}

export default function ProfilePanel() {
  const [profile, setProfile] = useState<any>(null);
  const [answers, setAnswers] = useState<any>(null);
  const [answersText, setAnswersText] = useState("{}");
  const [lists, setLists] = useState<Record<string, string>>({});
  const [resumes, setResumes] = useState<ResumeMeta[]>([]);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const [uploadName, setUploadName] = useState("");
  const [uploadTags, setUploadTags] = useState("");
  const [uploadDefault, setUploadDefault] = useState(false);
  const [file, setFile] = useState<File | null>(null);

  const LIST_KEYS = ["education", "experience", "projects", "certifications", "languages", "skills"];

  const load = useCallback(async () => {
    try {
      const data = await apiJson<{ profile: any; answers: any }>("/api/profile");
      setProfile(data.profile);
      setAnswers(data.answers);
      setAnswersText(JSON.stringify(data.answers, null, 2));
      const nextLists: Record<string, string> = {};
      for (const key of LIST_KEYS) nextLists[key] = JSON.stringify(data.profile[key] ?? [], null, 2);
      setLists(nextLists);
      setResumes(await apiJson<ResumeMeta[]>("/api/resumes"));
      setError("");
    } catch (e: any) {
      setError(e.message || String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const update = (path: (string | number)[], value: any) => setProfile((p: any) => setPath(p, path, value));

  const save = async () => {
    setError("");
    setMessage("");
    try {
      const nextProfile = structuredClone(profile);
      for (const key of LIST_KEYS) {
        try {
          nextProfile[key] = JSON.parse(lists[key] || "[]");
        } catch {
          throw new Error(`${key} is not valid JSON`);
        }
      }
      let parsedAnswers: any;
      try {
        parsedAnswers = JSON.parse(answersText || "{}");
      } catch {
        throw new Error("Saved answers are not valid JSON");
      }
      setSaving(true);
      const res = await apiJson<{ profile: any; answers: any }>("/api/profile", {
        method: "PUT",
        body: JSON.stringify({ profile: nextProfile, answers: parsedAnswers }),
      });
      setProfile(res.profile);
      setAnswers(res.answers);
      setAnswersText(JSON.stringify(res.answers, null, 2));
      setMessage("Profile saved.");
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  const upload = async () => {
    if (!file) {
      setError("Choose a resume file first.");
      return;
    }
    setError("");
    setMessage("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("name", uploadName);
      fd.append("is_default", String(uploadDefault));
      fd.append("tags", uploadTags);
      await apiJson("/api/resumes", { method: "POST", body: fd });
      setFile(null);
      setUploadName("");
      setUploadTags("");
      setUploadDefault(false);
      setResumes(await apiJson<ResumeMeta[]>("/api/resumes"));
      setMessage("Resume uploaded.");
    } catch (e: any) {
      setError(e.message || String(e));
    }
  };

  const removeResume = async (id: string) => {
    try {
      await apiJson(`/api/resumes/${id}`, { method: "DELETE" });
      setResumes(await apiJson<ResumeMeta[]>("/api/resumes"));
    } catch (e: any) {
      setError(e.message || String(e));
    }
  };

  if (!profile) return <div className="panel">Loading profile… {error && <div className="error">{error}</div>}</div>;

  const identity = profile.identity || {};
  const defaults = profile.defaults || {};
  const salary = defaults.salary_expectation || {};

  return (
    <div>
      {error && <div className="panel error">{error}</div>}
      {message && <div className="panel ok">{message}</div>}

      <div className="panel">
        <div className="row between">
          <h2>Identity</h2>
          <button className="btn primary" onClick={save} disabled={saving}>{saving ? "Saving…" : "Save profile"}</button>
        </div>
        <div className="grid g3">
          <div><label>First name</label><input value={identity.first_name || ""} onChange={(e) => update(["identity", "first_name"], e.target.value)} /></div>
          <div><label>Last name</label><input value={identity.last_name || ""} onChange={(e) => update(["identity", "last_name"], e.target.value)} /></div>
          <div><label>Preferred name</label><input value={identity.preferred_name || ""} onChange={(e) => update(["identity", "preferred_name"], e.target.value)} /></div>
          <div><label>Email</label><input value={identity.email || ""} onChange={(e) => update(["identity", "email"], e.target.value)} /></div>
          <div><label>Phone</label><input value={identity.phone || ""} onChange={(e) => update(["identity", "phone"], e.target.value)} /></div>
        </div>
        <h3>Address</h3>
        <div className="grid g3">
          <div><label>Line 1</label><input value={identity.address?.line1 || ""} onChange={(e) => update(["identity", "address", "line1"], e.target.value)} /></div>
          <div><label>Line 2</label><input value={identity.address?.line2 || ""} onChange={(e) => update(["identity", "address", "line2"], e.target.value)} /></div>
          <div><label>City</label><input value={identity.address?.city || ""} onChange={(e) => update(["identity", "address", "city"], e.target.value)} /></div>
          <div><label>State / Region</label><input value={identity.address?.state || ""} onChange={(e) => update(["identity", "address", "state"], e.target.value)} /></div>
          <div><label>Postal code</label><input value={identity.address?.postal_code || ""} onChange={(e) => update(["identity", "address", "postal_code"], e.target.value)} /></div>
          <div><label>Country</label><input value={identity.address?.country || ""} onChange={(e) => update(["identity", "address", "country"], e.target.value)} /></div>
        </div>
        <h3>Links</h3>
        <div className="grid g3">
          <div><label>GitHub</label><input value={identity.links?.github || ""} onChange={(e) => update(["identity", "links", "github"], e.target.value)} /></div>
          <div><label>LinkedIn</label><input value={identity.links?.linkedin || ""} onChange={(e) => update(["identity", "links", "linkedin"], e.target.value)} /></div>
          <div><label>Portfolio</label><input value={identity.links?.portfolio || ""} onChange={(e) => update(["identity", "links", "portfolio"], e.target.value)} /></div>
        </div>
      </div>

      <div className="panel">
        <h2>Application defaults</h2>
        <div className="grid g3">
          <div><label>Work authorization</label><input value={defaults.work_authorization ?? ""} onChange={(e) => update(["defaults", "work_authorization"], e.target.value)} /></div>
          <div><label>Requires sponsorship</label><input value={defaults.requires_sponsorship ?? ""} onChange={(e) => update(["defaults", "requires_sponsorship"], e.target.value)} /></div>
          <div><label>Notice period</label><input value={defaults.notice_period || ""} onChange={(e) => update(["defaults", "notice_period"], e.target.value)} /></div>
          <div><label>Earliest start</label><input value={defaults.earliest_start || ""} onChange={(e) => update(["defaults", "earliest_start"], e.target.value)} /></div>
          <div><label>Willing to relocate</label><input value={defaults.willing_to_relocate ?? ""} onChange={(e) => update(["defaults", "willing_to_relocate"], e.target.value)} /></div>
          <div><label>Phone country code</label><input value={defaults.phone_country_code || ""} onChange={(e) => update(["defaults", "phone_country_code"], e.target.value)} /></div>
          <div><label>Salary amount</label><input value={salary.amount ?? ""} onChange={(e) => update(["defaults", "salary_expectation", "amount"], e.target.value)} /></div>
          <div><label>Salary currency</label><input value={salary.currency || ""} onChange={(e) => update(["defaults", "salary_expectation", "currency"], e.target.value)} /></div>
          <div><label>Salary period</label><input value={salary.period || ""} onChange={(e) => update(["defaults", "salary_expectation", "period"], e.target.value)} /></div>
          <div><label>EEO preference</label><input value={defaults.eeo_preference || ""} onChange={(e) => update(["defaults", "eeo_preference"], e.target.value)} /></div>
          <div>
            <label>Marketing / newsletter opt-in</label>
            <select value={defaults.marketing_opt_in === true ? "true" : defaults.marketing_opt_in === false ? "false" : ""} onChange={(e) => update(["defaults", "marketing_opt_in"], e.target.value === "" ? null : e.target.value === "true")}>
              <option value="">Not set</option>
              <option value="false">No (leave unchecked)</option>
              <option value="true">Yes</option>
            </select>
          </div>
        </div>
      </div>

      <div className="panel">
        <h2>Profile sections (JSON)</h2>
        <p className="muted">Education, experience, projects, certifications, languages, skills. Edit as JSON arrays matching the example profile.</p>
        {LIST_KEYS.map((key) => (
          <div key={key} style={{ marginTop: 10 }}>
            <label>{key}</label>
            <textarea rows={key === "skills" ? 4 : 8} value={lists[key] || "[]"} onChange={(e) => setLists({ ...lists, [key]: e.target.value })} />
          </div>
        ))}
      </div>

      <div className="panel">
        <h2>Saved answers (JSON)</h2>
        <textarea rows={12} value={answersText} onChange={(e) => setAnswersText(e.target.value)} />
        <p className="muted">Saved question/answer pairs and portal notes (JSON).</p>
      </div>

      <div className="panel">
        <h2>Resumes</h2>
        <div className="grid g3">
          <div><label>File</label><input type="file" onChange={(e) => setFile(e.target.files?.[0] || null)} /></div>
          <div><label>Name (optional)</label><input value={uploadName} onChange={(e) => setUploadName(e.target.value)} placeholder="AI Engineer" /></div>
          <div><label>Tags (comma separated)</label><input value={uploadTags} onChange={(e) => setUploadTags(e.target.value)} /></div>
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <label style={{ margin: 0 }}><input type="checkbox" checked={uploadDefault} onChange={(e) => setUploadDefault(e.target.checked)} /> Default resume</label>
          <button className="btn primary" onClick={upload}>Upload resume</button>
        </div>
        <div style={{ marginTop: 12 }}>
          {resumes.length === 0 && <p className="muted">No resumes uploaded yet.</p>}
          {resumes.map((r) => (
            <div className="list-item" key={r.id}>
              <div>
                <strong>{r.name}</strong> {r.is_default && <span className="badge green">default</span>} <span className="badge">{r.filename}</span>
                {r.tags.map((t) => <span className="badge" key={t}>{t}</span>)}
                <div className="muted">{(r.size / 1024).toFixed(1)} KB</div>
              </div>
              <button className="btn danger small" onClick={() => removeResume(r.id)}>Delete</button>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
