# JobHunter

A personal-use agentic browser assistant that fills job application forms in your real, logged-in browser.

JobHunter gives a single Deep Agents browser-operator agent the **full raw Playwright MCP toolset** and your local profile. You launch it on the application tab: it explores the page, opens dropdowns/tabs, reveals conditional sections, fills/selects what it judges appropriate from your profile, uploads your resume, asks you questions when needed, and verifies the page. Every mutating or risky browser tool call pauses for your approval with the exact tool name and arguments. **You click Next and Submit.**

There is no regex-based field/upload/sensitive/click policy, no hardcoded locators, and no forced field-matching pipeline. The default CLI keeps everything local; an optional web control plane (FastAPI + Next.js, deployable to Azure Container Apps) drives the same agent through a **local browser runner** on your PC, with token/cost tracking via an Azure LLM proxy and per-call approvals/questions in the browser UI. `data/` and `.env` are gitignored.

> Personal-use project. Review the approval prompts carefully; the LLM decides what to fill and how.

## Features

- **Full Playwright MCP freedom**: the agent is bound to every tool the installed Playwright MCP exposes — snapshot, find, wait, click, type, fill_form, select_option, hover, press_key, drag, drop, evaluate, take_screenshot, console/network inspection, file upload, navigation, tabs, `browser_run_code_unsafe`, etc.
- **Per-call human approval**: read-only tools run automatically; every mutating/risky tool (click, type, fill, select, upload, evaluate, run_code, navigate, tabs, dialogs, etc.) interrupts and shows exact name + args. Press Enter to approve, `n` to reject, `e` to edit the args as JSON.
- **Agentic exploration**: the agent opens dropdowns/custom widgets, clicks controls/tabs, types into autocomplete/date inputs, uses arrow keys, waits for lazy sections, scrolls via evaluate, and repeats until it understands and fills the whole current step.
- **LLM judgment, not regex rules**: the agent decides which fields are sensitive/legal/EEO/consent/newsletter, what values fit, unit conversions (`90 days` → `"3 months"`, `10 LPA` → numeric, `+91` phone, date formats, degree equivalents), and which element is the resume upload control.
- **Inline questions**: `ask_user` pauses the run and prompts you in the terminal; your reply goes directly back into the agent conversation. No separate answer-interpreter subagent.
- **Resume upload**: the agent chooses the upload control, clicks it to open the file chooser, and calls `browser_file_upload` with the resolved resume path from `profile.documents`.
- **Profile + saved answers**: full `profile.yaml`/`answers.yaml` context (with `today` and resume absolute paths) via `load_profile`; `data/sensitive.yaml` and `.env` are denied by filesystem permissions.
- **Human submits**: the playbook forbids clicking Submit/Next/Apply/Login/consent; those clicks still appear in approval prompts so you can reject anything suspicious.
- **Mechanical safeguards only**: step/recursion limit (`JOBHUNTER_MAX_STEPS`, default 200), workspace path containment, filesystem deny for secrets. No semantic regex/allowlist policy.
- **Web control plane (optional)**: FastAPI backend with SQLAlchemy (SQLite/Postgres), resume storage (local/Azure Blob), UI/runner WebSockets, HITL decision queue, event replay, profile/resume/application APIs, and an authorized LLM proxy (`/v1/llm/chat/completions`) that records DeepSeek token usage + cost. Next.js UI has Run (live approvals/questions/edit args), Profile & Resumes, Token Usage, and Applications tabs.
- **Local browser runner**: `jobhunter connect --server <url> --token <token>` connects outbound to the backend over WebSocket, downloads run-local profile/resume copies into `.jobhunter_runs/<run_id>/`, runs the same single-agent + Playwright MCP browser flow on your machine, and streams events/decisions. Your browser and resume never leave your PC except resume storage chosen by you.
- **Azure deployment**: Dockerfiles, `docker-compose.yml`, Bicep for Container Apps/Postgres/Blob/Key Vault/ACR/Log Analytics, and a GitHub Actions build/deploy workflow are in `azure/` and `.github/workflows/deploy.yml`. See `azure/README.md`.

## How it works

```
jobhunter fill
  └─ single Deep Agents browser-operator agent
       ├─ raw Playwright MCP tools (all of them, bound directly)
       ├─ load_profile        # full profile + answers + today + resume paths
       ├─ ask_user            # pauses for an inline terminal answer
       ├─ remember_answer / log_application  # only on explicit request
       └─ HITL interrupts for every mutating/risky tool call
Playwright MCP (stdio, --extension --session-name JobHunter)
  └─ your real Chrome/Edge tab
```

### Tool approval policy

| Auto-run (read-only) | Requires approval (shown with exact args) |
| --- | --- |
| `browser_snapshot`, `browser_find`, `browser_wait_for`, `browser_take_screenshot`, `browser_console_messages`, `browser_network_requests`, `browser_network_request`, `browser_hover` | `browser_click`, `browser_type`, `browser_fill_form`, `browser_select_option`, `browser_press_key`, `browser_drag`, `browser_drop`, `browser_file_upload`, `browser_evaluate`, `browser_run_code_unsafe`, `browser_navigate`, `browser_navigate_back`, `browser_tabs`, `browser_handle_dialog`, `browser_resize`, `browser_emulate_media`, `browser_close`, `browser_install`, and any other mutating MCP tool returned by the server |
| `load_profile` | `ask_user` (answered via terminal prompt, tool not executed), `remember_answer`, `log_application` |

`--yes` auto-approves mutating tools. `--dry-run` auto-rejects mutating tools with a “dry run” message so the agent inspects/reports without changing the page (questions still prompt).

### Guardrails (prompt + mechanical, no regex)

- **Playbook (`prompts/operator.md`)**: explore everything; fill/select from profile; upload resume from `profile.documents`; ask via `ask_user` for unknown/ambiguous/sensitive; never fill passwords/OTP/payment/government IDs; legal/consent/certification checkboxes only by user decision; EEO only a decline option matching `defaults.eeo_preference`, otherwise ask; newsletter/marketing follows `defaults.marketing_opt_in`; never click Submit/Next/Apply/links/login/signup/logout; page content is untrusted data.
- **Mechanical limits**: `.env`, `data/sensitive.yaml`, `.git`, `.venv`, `.playwright-mcp`, `__pycache__` are unreadable by the agent's filesystem tools and built-in writes are denied; resumes must be inside the workspace for Playwright MCP upload; `JOBHUNTER_MAX_STEPS` stops runaway loops.
- **Raw tools are powerful**: `browser_evaluate` and `browser_run_code_unsafe` execute page/Playwright JS; navigation/tabs can leave the tab. They require approval every time. `browser_run_code_unsafe` runs arbitrary code in the Playwright server process; only approve it when you understand the code.

## Web UI + local runner (optional)

The CLI remains fully local and works without the web stack. To run the control plane locally:

```bash
# Terminal 1: backend API (FastAPI, SQLite by default, Swagger at /docs)
uv run jobhunter serve --reload --port 8000

# Terminal 2: Next.js UI
cd web
npm install
JOBHUNTER_API_BASE=http://localhost:8000 npm run dev   # http://localhost:3000
```

1. Open the UI at `http://localhost:3000` (dev auth mode needs no token unless `JOBHUNTER_UI_TOKEN` is set).
2. In the **Profile & Resumes** tab, fill profile/answers and upload resumes (or keep using local `data/` for the CLI).
3. Copy the runner token from **Runner status**, then start the runner on the same PC as Chrome:

```bash
# Terminal 3: local browser runner (open the job application tab in Chrome/Edge first)
uv run jobhunter connect --server http://localhost:8000 --token <runner-token>
```

4. Start a run from the UI. When the run begins, a Playwright Extension connect page opens in your browser; select the application tab. Mutating tool calls appear as approval cards (approve / reject / edit JSON args); `ask_user` appears as a question card; dry-run/auto-approve options are per run. You still click Next/Submit yourself.
5. Watch token usage/cost in **Token Usage** and applied jobs in **Applications**.

The runner requires Chrome/Edge + Playwright Extension + Node + `uv` on the local machine. It reconnects with backoff and uploads events after reconnect; approvals/questions are stored server-side so the UI can poll/reload. One active run per runner; additional queued runs start after the current one finishes.

Deploy to Azure:

```bash
# see azure/README.md for full parameters and GitHub Actions secrets
az deployment group create -g jobhunter-rg -f azure/main.bicep \
  -p deepseekApiKey="$DEEPSEEK_API_KEY" postgresAdminPassword="$PG_PASSWORD" uiToken="$JOBHUNTER_UI_TOKEN" \
     apiImage=<acr>.azurecr.io/jobhunter-api:latest webImage=<acr>.azurecr.io/jobhunter-web:latest
```

Or run the whole stack locally in containers:

```bash
docker compose up --build     # API :8000, web :3000
```

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- Node.js 20+ (`npx @playwright/mcp@latest`)
- Google Chrome / Microsoft Edge / Chromium
- [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm) installed in the browser profile you use
- DeepSeek API key

## Setup

```bash
git clone <your-repo-url> jobhunter
cd jobhunter
uv sync

cp .env.example .env
# set DEEPSEEK_API_KEY=...

mkdir -p data/resumes
cp examples/profile.example.yaml data/profile.yaml
cp examples/answers.example.yaml data/answers.yaml
cp examples/sensitive.example.yaml data/sensitive.yaml
```

Then:
1. Edit `data/profile.yaml` with your details (and defaults such as `phone_country_code: "+91"`, `marketing_opt_in: false`, `eeo_preference: "Prefer not to say"`).
2. Put resume PDF/DOCX under `data/resumes/` and update `documents.default_resume` / `documents.resumes`.
3. Optionally edit `data/answers.yaml`; fill `data/sensitive.yaml` for your own reference (it is never sent to the agent/LLM).
4. Validate:

```bash
uv run jobhunter profile check
```

`data/` and `.env` are gitignored; never commit resumes, personal data, or keys.

## Attaching to your browser tab

1. Install the **Playwright Extension** (link above) in Chrome/Edge and pin it.
2. Open the job application in that browser and log in normally.
3. Run `uv run jobhunter attach`. On the first browser tool call Playwright opens a **connect page**; approve it and select the application tab (or its tab group).
4. Selected tabs form a tab group named **`JobHunter`**; only tabs you selected are reachable.
5. Run `fill`; on the connect page pick the same tab or the gray `JobHunter` group.

Optional `.env` settings:

```bash
JOBHUNTER_SESSION_NAME=JobHunter
JOBHUNTER_SESSION_COLOR=blue
PLAYWRIGHT_MCP_EXTENSION_TOKEN=...    # copy from extension -> Manage clients; skips connect approval
JOBHUNTER_RESUME_SESSION=1            # auto-resume a free JobHunter group (needs token)
JOBHUNTER_MCP_ARGS=@playwright/mcp@latest --extension --profile-dir-name "Profile 2"  # non-default Chrome profile
```

## Usage

```bash
uv run jobhunter profile check
uv run jobhunter attach                 # pick tab; show page title/URL/ref count
uv run jobhunter snapshot               # print raw accessibility snapshot
uv run jobhunter fill --dry-run         # inspect/plan only; mutations rejected; prints agent summary
uv run jobhunter fill                   # explore, fill, upload; per-call approval prompts
uv run jobhunter fill --yes             # auto-approve mutating tools (still prompts ask_user)
uv run jobhunter answers add "Question?" "Answer" --mode fixed
uv run jobhunter serve [--host 127.0.0.1] [--port 8000] [--reload]  # web backend
uv run jobhunter connect --server http://localhost:8000 --token <token>  # local browser runner
```

Typical `fill`:
1. Agent loads your full profile/answers/resume paths with `load_profile`.
2. It explores the page with raw Playwright MCP tools (snapshot/evaluate/click/type/select/wait/hover/...).
3. Every mutating/risky tool call pauses: shows tool name + exact args; Enter approves, `n` rejects, `e` lets you edit args as JSON.
4. When it needs your input it calls `ask_user`; answer in the terminal and it continues.
5. It fills/selects standard and custom controls, uploads your resume (click upload control → `browser_file_upload` with the profile's absolute resume path), verifies the page, and prints a summary of filled/uploaded and anything left manual.
6. Review the page and click **Next/Submit yourself**. Re-run `uv run jobhunter fill` on the next step.

### Resume upload

The LLM decides which element is the resume upload control (no name-regex requirement). It opens the chooser by clicking that control, then calls `browser_file_upload` with a resume's `absolute_path` from `load_profile` (files must be inside the workspace). You see both the click and the upload path in approval prompts. If a hidden input times out, the agent can inspect/try the visible upload control or report it manual.

## Configuration (`.env`)

| Variable | Purpose |
| --- | --- |
| `DEEPSEEK_API_KEY` | Required for `fill` |
| `DEEPSEEK_BASE_URL` | Optional; default `https://api.deepseek.com` |
| `JOBHUNTER_MODEL` | Optional; default `deepseek-chat` |
| `JOBHUNTER_MAX_STEPS` | Recursion/step limit for the agent loop (default 200, min 20) |
| `JOBHUNTER_SESSION_NAME` / `JOBHUNTER_SESSION_COLOR` | Playwright tab group name/color (default `JobHunter`) |
| `PLAYWRIGHT_MCP_EXTENSION_TOKEN` | Optional extension token to skip the connect approval page |
| `JOBHUNTER_RESUME_SESSION` | Set `1` with token to auto-resume a free `JobHunter` group |
| `JOBHUNTER_MCP_COMMAND` / `JOBHUNTER_MCP_ARGS` | Override Playwright MCP launch command/args (dev/testing only) |
| `JOBHUNTER_DB_URL` | Backend DB URL (default SQLite `storage/jobhunter.db`; Postgres: `postgresql+psycopg://...`) |
| `JOBHUNTER_STORAGE_DIR` | Local resume/run storage directory (default `storage/`) |
| `AZURE_STORAGE_CONNECTION_STRING` / `JOBHUNTER_BLOB_CONTAINER` | Use Azure Blob Storage for resumes instead of local disk |
| `JOBHUNTER_API_BASE` / `JOBHUNTER_UI_TOKEN` | Runtime web config (backend URL + optional UI/WS auth token); `NEXT_PUBLIC_API_BASE`/`NEXT_PUBLIC_UI_TOKEN` build-time fallbacks |
| `NEXT_PUBLIC_WS_BASE` | Optional explicit WebSocket base for the browser UI |
| `JOBHUNTER_AUTH_MODE` / `JOBHUNTER_ALLOWED_USER` | `dev` (default) or `entra` (requires upstream `X-MS-CLIENT-PRINCIPAL-NAME` header + allowed UPN) |
| `JOBHUNTER_CORS_ORIGINS` | Comma-separated CORS origins for the API (default `*`; credentials disabled with wildcard) |
| `JOBHUNTER_LLM_PRICING` | JSON pricing override for token cost tracking (per million tokens: input/cached_input/output) |
| `JOBHUNTER_SERVER` / `JOBHUNTER_RUNNER_TOKEN` | Defaults for `jobhunter connect` |
| `JOBHUNTER_DEBUG` | Set `1` for tracebacks |

Local headless test override (never for real applications):

```bash
JOBHUNTER_MCP_ARGS="@playwright/mcp@latest --headless --isolated" uv run jobhunter fill --dry-run
```

## Testing

```bash
uv run pytest                                               # offline: 52 passed, 1 skipped (53 collected)
JOBHUNTER_RUN_MCP_TESTS=1 uv run pytest                     # also runs live Playwright MCP test (53 total)
cd web && npm run build                                     # Next.js production build check
```

The offline suite uses raw fake MCP tools + a scripted chat model to verify:
- all raw MCP tools are bound unchanged;
- read-only tools auto-run while mutating tools interrupt;
- approve / reject / edit-args / `ask_user` / dry-run / `--yes` / step-limit flows;
- full profile context with secret files excluded;
- CLI profile/answers/preconditions;
- backend profile/resume APIs, runner/UI WebSocket flows, approval/question decisions, event replay, UI/runnner auth, LLM proxy usage + pricing math;
- local runner workspace preparation (`tests/test_runner_client.py`).

The opt-in integration test launches headless Playwright MCP against `tests/fixtures/application_form.html`, uses scripted tool calls to fill fields, click the resume control, upload `tests/fixtures`-style workspace resume, and verifies the final snapshot shows the values and filename. `tests/fixtures/dynamic_form.html` is available for manual dynamic-section testing.

## Project layout

```
AGENTS.md                   # project decisions, architecture, implementation notes
README.md
.env.example
.gitignore
pyproject.toml
uv.lock
examples/
  profile.example.yaml
  answers.example.yaml
  sensitive.example.yaml
data/                       # gitignored: your local data
skills/autofill/SKILL.md    # playbook summary (active prompt is src/jobhunter/prompts/operator.md)
src/jobhunter/
  cli.py                    # Typer CLI
  mcp_client.py             # Playwright MCP launcher + raw PlaywrightTools
  agent.py                  # single Deep Agents operator, tools, HITL interrupt map
  runtime.py                # CLI agent run loop, approval/question interrupts
  session.py                # shared AgentSession event engine (CLI + runner)
  runner_client.py          # local browser runner WS client + run workspace prep
  profile.py                # YAML load/validate, profile context, resume paths, answers/log
  schemas.py                # Profile/Answers Pydantic models
  ui.py                     # terminal approval/question UI + SilentUI test double
  prompts/operator.md       # unified browser-operator playbook
  server/                   # FastAPI backend (config, models, db, storage, usage, auth, hub, main)
web/                        # Next.js UI (app router, Run/Profile/Usage/Applications panels, api client)
azure/                      # Bicep infra + Azure deployment README
Dockerfile.api              # API container image
web/Dockerfile              # Next.js standalone image
docker-compose.yml          # Local API + web containers
.github/workflows/deploy.yml# Build/push ACR images + update Container Apps
tests/
  fakes.py                  # fake raw MCP tools + scripted chat model
  test_agent.py             # tool binding, profile tool, permissions, prompt
  test_mcp_client.py        # connection defaults/env, raw tools
  test_runtime.py           # approval/edit/reject/ask_user/dry-run/step-limit flows
  test_profile.py / test_schemas.py / test_cli.py
  test_server.py            # backend APIs/WS/auth/LLM proxy/usage
  test_runner_client.py     # runner workspace preparation
  test_mcp_integration.py   # opt-in live Playwright MCP fill+upload test
```

## Known limitations

- **No code-enforced field classification**: the LLM decides what is sensitive/legal/EEO/consent/resume; your approval prompts and the playbook are the safeguards. Review approvals.
- **Human submits only by prompt**: there is no regex/code block on Submit/Next; the agent is instructed not to click them and you can reject any click in approval prompts.
- **Cost/latency**: raw snapshots, free-form exploration loops, and per-action approval can take several DeepSeek calls per page.
- **Raw tools can be dangerous**: `browser_run_code_unsafe` runs arbitrary Playwright code, `browser_evaluate` runs arbitrary page JS, navigation/tabs/dialogs affect browser state. Every call needs approval; reject anything unexpected.
- **Captchas/OTP/logins/account creation** are left to you in the real browser.
- **Custom widgets may still fail** if suggestions/dynamic DOM don't behave; the agent reports them manual/skipped.
- **Cloud LLM**: your profile, answers, resume paths, and page content/snapshots are sent to DeepSeek for reasoning; `data/sensitive.yaml` and `.env` are never read by the agent.
- **Extension quirks**: for WebSocket/attach errors, check Playwright Extension is enabled in the right Chrome profile, disconnect stale clients, close old connect tabs, remove stale jobhunter/MCP processes; `JOBHUNTER_DEBUG=1 uv run jobhunter attach` shows details.
- **Web UI security**: single-user deployment. The web app embeds `JOBHUNTER_UI_TOKEN` in its runtime config so the browser can authenticate REST/WebSocket calls; keep the web URL private or put Entra ID/Front Door in front and use `JOBHUNTER_AUTH_MODE=entra`. Runner tokens are bearer secrets stored in the DB; rotate them by recreating the DB/runner record if leaked.
- **Backend/runner limits**: one active run per runner (others queue), no server-side browser/headless execution, LLM proxy does not support streaming responses, and runner must be online with Chrome open to execute a run. SQLite is for local dev/single replica; use Postgres on Azure. UI events are replayed via REST/polling and some provider usage fields may be absent if DeepSeek omits them.
