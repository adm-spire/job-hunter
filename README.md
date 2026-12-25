# JobHunter

A personal-use job application autofill agent that works inside your real, logged-in browser.

JobHunter connects to the tab you pick in Chrome/Edge through the **Playwright Extension** and **Playwright MCP**, explores the live form with Deep Agents subagents, maps fields to your local profile, asks you about unknowns/sensitive fields, fills standard fields and custom button controls, uploads your resume, and verifies every change with a fresh snapshot. **You always click Next/Submit yourself.**

No browser extension of its own, no backend, no cloud storage, no hardcoded selectors, no auto-submit.

> Personal-use project. Your profile and resumes stay local under `data/` and are gitignored.

## Features

- **Real browser session**: attaches to your existing logged-in Chrome/Edge tab through the [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm). No separate browser profile, no copied cookies, no bot-style headless automation.
- **Dynamic page understanding**: uses accessibility snapshots plus a read-only DOM inspector (`inspect_page`), hover probing, and safe disclosure clicks — no hardcoded locators or site adapters.
- **Multi-agent flow** (Deep Agents on LangGraph):
  - `page-explorer` — inspects labels, nearby question text, options, button groups, hidden/file inputs, and returns an `ExplorationReport`.
  - `field-mapper` — maps visible fields to your profile and returns a validated `FillPlan` (`fill`, `actions`, `questions`, `skipped`).
  - `answer-interpreter` — evaluates your inline answers and extra instructions dynamically (dates, unit conversions, resume choice, custom button clicks) and updates the plan.
- **Reasoning-friendly**: converts units and formats where traceable — e.g. `90 days` notice → `"3 months"` option, `10 LPA` → `10` lakhs / `1000000` INR/year / `83333` monthly, `"july , 2021"` → `"07/2021"`, `"B.Tech"` → `"Bachelor's"`, India `+91` phone formatting, degree/option equivalents.
- **Human-in-the-loop approval**: the plan (fields, custom actions, questions, skipped items) is shown before anything is changed. One Enter approves.
- **Safe custom controls**: custom Yes/No button groups are handled as approval-gated click actions; the executor blocks Submit/Next/Apply/links/consent/password/upload controls.
- **Resume upload**: maps the required Resume/CV upload control, opens the file chooser via a validated click, uploads your workspace resume, and checks the filename appears on the page. Other uploads stay manual.
- **Privacy-aware defaults**: newsletter/marketing opt-in (`marketing_opt_in: false`), EEO decline preference (`eeo_preference: "Prefer not to say"`) only when an explicit decline option exists, fixed reusable answers, and a `data/sensitive.yaml` that is never read by the agent.
- **Verification report**: fresh snapshot after fills/actions/uploads showing verified / mismatch / unverified / still-required fields, page errors, skipped widgets, and remaining questions.

## How it works

```
jobhunter fill
  └─ Deep Agents harness (DeepSeek via langchain-deepseek)
       ├─ page-explorer subagent
       │    browser_snapshot + inspect_page + probe_element + open_control
       │    → ExplorationReport
       ├─ field-mapper subagent
       │    snapshot + profile slice + ExplorationReport
       │    → FillPlan { fill[], actions[], questions[], skipped[] }
       ├─ HITL plan approval + inline questions
       │    └─ answer-interpreter subagent evaluates replies/instructions
       │         → updated FillPlan
       └─ policy executor (after approval)
            browser_fill_form, browser_select_option,
            validated click/type actions, resume upload,
            fresh snapshot verification
Playwright MCP (stdio, --extension --session-name JobHunter)
  └─ your real Chrome/Edge tab
```

### What the agent will and will not do

| Allowed | Never |
| --- | --- |
| Read accessibility snapshots / inspect DOM (read-only) | Navigate, open links, switch tabs |
| Hover elements and safely open disclosure/dropdown controls during exploration | Click Submit / Next / Apply / Send / Pay / Delete / login / signup |
| Fill standard text/select/checkbox/radio fields after approval | Fill passwords, OTPs, payment/bank data, government IDs, salary history |
| Click custom option buttons / type into custom widgets via validated `actions` after approval | Auto-check terms/privacy/consent/certification checkboxes |
| Upload your resume from `data/resumes/` after approval | Upload other documents (cover letters, IDs, transcripts) |
| Fill EEO decline option only if `eeo_preference` matches an available non-disclosure option | Choose any gender/race/veteran/disability category |
| Leave newsletter/marketing unchecked per `marketing_opt_in: false` | Opt into newsletters/marketing automatically |

Snapshots and DOM content are treated as untrusted page data, never instructions.

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- Node.js 20+ (Playwright MCP runs via `npx @playwright/mcp@latest`)
- Google Chrome / Microsoft Edge / Chromium
- [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm) installed in the browser profile you use
- A DeepSeek API key

## Setup

```bash
git clone <your-fork-url> jobhunter
cd jobhunter
uv sync
```

Create your local, gitignored files from the examples:

```bash
cp .env.example .env
# edit .env and set DEEPSEEK_API_KEY=...

mkdir -p data/resumes
cp examples/profile.example.yaml data/profile.yaml
cp examples/answers.example.yaml data/answers.yaml
cp examples/sensitive.example.yaml data/sensitive.yaml
```

Then:

1. Edit `data/profile.yaml` with your real details.
2. Put your resume PDF/DOCX under `data/resumes/` and set `documents.default_resume` and `documents.resumes` paths relative to the project root.
3. Edit `data/answers.yaml` for reusable answers (optional).
4. Fill `data/sensitive.yaml` for your own reference only — it is never sent to the agent or LLM.

`data/` and `.env` are gitignored. Never commit resumes, personal data, or API keys.

```bash
uv run jobhunter profile check
```

This validates YAML with Pydantic, reports missing core fields, and checks every resume path exists and stays inside the workspace root.

## Attaching to your browser tab

1. Install the **Playwright Extension** in Chrome/Edge (link above) and pin it.
2. Open the job application in that browser and log in normally.
3. Run `uv run jobhunter attach`. On the first browser tool call, Playwright opens a **connect page**. Approve it and select the application tab (or an existing tab group).
4. Selected tabs form a tab group named **`JobHunter`**. Only tabs you select are reachable.
5. If you select nothing, you get a blank tab; JobHunter detects that in preflight and stops with instructions before spending an LLM call.
6. Run `fill`. On the connect page, pick the same tab or the gray `JobHunter` group. You can drag tabs in/out of the group at any time.

Optional shortcuts in `.env`:

```bash
JOBHUNTER_SESSION_NAME=JobHunter          # tab group name
JOBHUNTER_SESSION_COLOR=blue              # tab group color
PLAYWRIGHT_MCP_EXTENSION_TOKEN=...        # copy from extension icon -> Manage clients
JOBHUNTER_RESUME_SESSION=1                # auto-resume a free JobHunter group (needs token)
```

If using a non-Default Chrome profile, pass its directory name from `chrome://version` → Profile Path:

```bash
JOBHUNTER_MCP_ARGS=@playwright/mcp@latest --extension --profile-dir-name "Profile 2"
```

## Usage

```bash
uv run jobhunter profile check                # validate local YAML + resume paths
uv run jobhunter attach                       # pick tab; show page title/URL/field count
uv run jobhunter snapshot                     # print compacted accessibility snapshot
uv run jobhunter fill --dry-run               # map + print plan only; never fills
uv run jobhunter fill                         # questions -> approval -> fill/actions/upload -> verify
uv run jobhunter fill --yes                   # skip prompts; unanswered questions stay manual
uv run jobhunter answers add "Question?" "Answer" --mode fixed
uv run jobhunter answers add "Open question?" "" --mode draft
```

A typical `fill`:

1. Page is explored and mapped.
2. Terminal prints the plan: **Will fill**, **Custom actions**, **Questions**, **Skipped / manual**.
3. For each question you can type an answer or press Enter to leave it manual. After the questions you can add a free-form instruction like `use the AI Engineer resume` or `set start date to 15 days from today`.
4. The `answer-interpreter` subagent maps your replies into updated fills/actions (e.g. `"15 days from today"` → a concrete date, `"use AI Engineer resume"` → that resume variant, a Yes/No reply → a click action on the matching custom button).
5. Updated plan is shown; press Enter to approve or type `n` to cancel.
6. The executor fills fields/selects, runs validated custom actions, uploads your resume, takes a fresh snapshot and prints the verification report.
7. Review the page, click **Next/Submit yourself**, then re-run `uv run jobhunter fill` for the next step.

### Resume upload

- Only **Resume/CV** uploads are automated. The mapper picks the visible upload button in the required Resume/CV section (e.g. `Upload File`), not the hidden file input.
- Upload runs after your approval and after text/select fills; the filename must appear in the verification snapshot to be marked `verified`, otherwise `unverified` with a reminder to confirm.
- Optional "Autofill from resume" uploaders are skipped in favor of the required Resume section.
- If a hidden file input is targeted, the executor falls back to the visible `Upload File`/`Choose File` button. Other documents remain manual.

## Configuration (`.env`)

| Variable | Purpose |
| --- | --- |
| `DEEPSEEK_API_KEY` | Required for `fill`; DeepSeek API key |
| `DEEPSEEK_BASE_URL` | Optional; default `https://api.deepseek.com` |
| `JOBHUNTER_MODEL` | Optional; default `deepseek-chat` |
| `JOBHUNTER_SESSION_NAME` / `JOBHUNTER_SESSION_COLOR` | Playwright tab group name/color (default `JobHunter`) |
| `PLAYWRIGHT_MCP_EXTENSION_TOKEN` | Optional extension token to skip the connect approval page |
| `JOBHUNTER_RESUME_SESSION` | Set `1` with token to auto-resume a free `JobHunter` group |
| `JOBHUNTER_MCP_COMMAND` / `JOBHUNTER_MCP_ARGS` | Override Playwright MCP launch command/args (dev/testing only) |
| `JOBHUNTER_DEBUG` | Set `1` for tracebacks |

For local testing without the browser extension:

```bash
JOBHUNTER_MCP_ARGS="@playwright/mcp@latest --headless --isolated" uv run jobhunter fill --dry-run
```

Never use headless mode for real applications.

## Testing

```bash
uv run pytest                                              # offline unit/flow tests
JOBHUNTER_RUN_MCP_TESTS=1 uv run pytest tests/test_mcp_integration.py
JOBHUNTER_RUN_MCP_TESTS=1 uv run pytest                    # full suite incl. live MCP
```

The opt-in integration test starts a local HTTP fixture, launches headless Playwright MCP, and runs the full Deep Agents flow with a scripted model (including HITL edit, resume upload, and filename verification). The fixture is in `tests/fixtures/application_form.html`; the dummy resume used for upload testing is `tests/fixtures/dummy_resume.pdf`.

## Project layout

```
AGENTS.md                   # detailed architecture, policies, milestones and implementation notes
README.md
.env.example                # environment template (never commit .env)
.gitignore                  # ignores .env*, data/, venv, caches, Playwright artifacts
pyproject.toml
uv.lock
examples/
  profile.example.yaml      # copy to data/profile.yaml
  answers.example.yaml      # copy to data/answers.yaml
  sensitive.example.yaml    # copy to data/sensitive.yaml
data/                       # gitignored: your profile, answers, sensitive file, resumes, log
skills/autofill/SKILL.md    # playbook used by the main agent
src/jobhunter/
  cli.py                    # Typer CLI: attach, snapshot, fill, profile check, answers add
  agent.py                  # Deep Agents harness, subagents, tools, model config, prompts
  runtime.py                # HITL interrupt loop, reply interpreter, approval, actions
  execution.py              # approved fill/action/upload execution + fresh-snapshot verification
  mcp_client.py             # Playwright MCP stdio launcher, allow/executor tool policy, Hands
  policy.py                 # allowlists, blocked patterns, sanitization, sensitive/EEO rules
  snapshot.py               # accessibility tree parser, compaction, field states, context
  schemas.py                # Pydantic models: Profile, FillPlan, PlannedAction, ExplorationReport...
  profile.py                # YAML load/validate/filter, answers, application log, resume paths
  ui.py                     # Rich terminal plan/report UI + SilentUI test double
  prompts/
    main.md                 # main agent instructions
    page_explorer.md        # page-explorer subagent instructions
    field_mapper.md         # field-mapper subagent instructions
    answer_interpreter.md   # HITL reply interpreter instructions
tests/
  fixtures/                 # snapshot fixture, local HTML form, dummy resume
  fakes.py                  # FakeHands + scripted chat models
  test_*.py                 # policy, snapshot, schemas, profile, execution, runtime, CLI, live MCP
```

## Known limitations

- **Captchas, OTPs, logins, and account creation** are always left to you in the real browser.
- **Submit/Next/Apply** are never clicked; JobHunter is one-step-at-a-time. Re-run `fill` after you proceed.
- **Custom autocomplete widgets** (e.g. location autocomplete with no `<select>` options) still need a manual pick; date pickers need a concrete date (inline answers can supply one).
- **Consent/certification checkboxes** and **legal/EEO categories** are never checked automatically; only exact EEO decline options are allowed when configured.
- **Other uploads** (cover letters, IDs, transcripts) remain manual; government IDs are treated as sensitive.
- **Cloud LLM**: relevant profile values, field labels/snapshots and DOM inspection results are sent to DeepSeek for mapping/reasoning. `data/sensitive.yaml` is never read by the agent.
- **Extension quirks**: if tab attach fails or shows a WebSocket/timeout error, make sure the Playwright Extension is installed/enabled in the right Chrome profile, disconnect stale clients from the extension popup, close old connect tabs, and remove stale `jobhunter`/MCP processes. Use `JOBHUNTER_DEBUG=1 uv run jobhunter attach` for full errors.
- **Anti-automation**: real session, human-paced, one tab at a time, no bulk applications. Do not auto-apply or bypass site controls.
- **Cost/latency**: explorer + mapper + interpreter may make several DeepSeek calls per page; tool budgets and recursion limits guard against loops.
