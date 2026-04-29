# docutrail

AI-powered trail mapper that crawls any web app flow and generates production-ready [Docusaurus](https://docusaurus.io/) MDX documentation — automatically.

---

## What It Does

docutrail opens a real browser (via Playwright), visits your target URL, extracts the DOM, detects user-facing steps using an AI model, executes those steps in sequence, captures before/after page snapshots and optional screenshots, then generates a fully formatted MDX guide.

You review the output interactively (CLI) or via REST API (for headless/frontend use). You can correct, reorder, add steps, or re-crawl entirely — docutrail keeps a revision history of every change.

---

## Architecture Overview

```
┌──────────────────────────────────────────────────────────────┐
│                        docutrail                             │
│                                                              │
│  CLI (Typer)                  API (FastAPI)                  │
│  main.py                      api/server.py                  │
│       │                              │                       │
│       └──────────┬───────────────────┘                       │
│                  ▼                                           │
│           core/ modules                                      │
│  ┌────────────────────────────────────┐                      │
│  │ extractor.py   → DOM → PageSnapshot│                      │
│  │ analyzer.py    → AI → DetectedSteps│                      │
│  │ flow_runner.py → Playwright actions│                      │
│  │ mdx_generator.py → MDX string      │                      │
│  │ docusaurus_writer.py → file write  │                      │
│  │ review_loop.py → CLI feedback      │                      │
│  │ patch_engine.py → revision history │                      │
│  │ providers.py   → LLM config        │                      │
│  └────────────────────────────────────┘                      │
│                                                              │
│  models.py  →  all shared Pydantic models                    │
└──────────────────────────────────────────────────────────────┘
```

The `core/` modules are pure business logic — no CLI or API coupling. Both the CLI and API import and reuse the same functions.

---

## Tech Stack

| Component | Library |
|---|---|
| Browser automation | `playwright` (async) |
| HTML parsing | `beautifulsoup4` + `lxml` |
| HTML → Markdown | `markdownify` |
| AI step detection | `litellm` (provider-agnostic) |
| CLI | `typer` + `rich` + `questionary` |
| REST API | `fastapi` + `uvicorn` |
| Real-time streaming | `sse-starlette` (Server-Sent Events) |
| Data models | `pydantic` v2 |
| Config | `python-dotenv` |

---

## Requirements

- Python 3.11 or newer
- At least one AI provider API key (Gemini is the default)

---

## Installation

### 1. Clone the repo

```bash
git clone https://github.com/yourusername/docutrail.git
cd docutrail
```

### 2. Create a virtual environment

```bash
python -m venv .venv
source .venv/bin/activate        # macOS / Linux
# .venv\Scripts\activate         # Windows
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

Or install as a package (gives you the `docutrail` command globally):

```bash
pip install -e .
```

### 4. Install Playwright browser

```bash
playwright install chromium
```

### 5. Configure API keys

```bash
cp .env.example .env
```

Open `.env` and fill in at least one key:

```env
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...
GOOGLE_API_KEY=AIza...
GROQ_API_KEY=gsk_...
MISTRAL_API_KEY=...
```

---

## Supported AI Providers

| Provider key | Default model | Env var | Notes |
|---|---|---|---|
| `gemini` | `gemini/gemini-2.0-flash` | `GOOGLE_API_KEY` | |
| `claude` | `claude-haiku-3-5-20241022` | `ANTHROPIC_API_KEY` | |
| `openai` | `gpt-4o-mini` | `OPENAI_API_KEY` | |
| `groq` | `groq/llama-3.3-70b-versatile` | `GROQ_API_KEY` | |
| `mistral` | `mistral/mistral-small-latest` | `MISTRAL_API_KEY` | |
| `claude-code` | `sonnet` | *(none)* | Uses installed Claude Code CLI |

Override the model for any provider:

```bash
docutrail run https://example.com --goal "..." --provider openai --model gpt-4o
```

---

## Using Claude Code as Provider

If you have [Claude Code](https://claude.ai/code) installed, you can use it as the AI backend — **no API key env var required**. docutrail calls the `claude` CLI as a subprocess using your existing Claude Code login session.

### How it works

Instead of making HTTP calls through LiteLLM, docutrail runs:

```bash
claude --bare --output-format json --model sonnet -p "<prompt>"
```

The `--bare` flag skips plugin and MCP discovery for faster startup. The `--output-format json` flag gives a structured response that docutrail parses. Authentication comes from your existing `claude login` session — nothing extra to configure.

### Setup

**1. Install Claude Code**

Download and install from [claude.ai/code](https://claude.ai/code), or via npm:

```bash
npm install -g @anthropic-ai/claude-code
```

**2. Log in**

```bash
claude login
```

Follow the OAuth flow in your browser. Credentials are stored locally and reused for all future `claude` CLI calls including docutrail.

**3. Verify the CLI works**

```bash
claude -p "Say hello" --model sonnet
```

**4. Run docutrail with `--provider claude-code`**

```bash
docutrail run https://github.com/login \
  --goal "How to log in to GitHub" \
  --provider claude-code
```

No `.env` changes needed.

### Available models

Pass any of these to `--model`:

| Alias | Maps to |
|---|---|
| `sonnet` *(default)* | Claude Sonnet (latest) |
| `opus` | Claude Opus (most capable) |
| `haiku` | Claude Haiku (fastest) |

```bash
# Use Opus for more complex pages
docutrail run https://app.example.com/onboarding \
  --goal "How to complete onboarding" \
  --provider claude-code \
  --model opus

# Use Haiku for speed
docutrail run https://app.example.com/login \
  --goal "How to log in" \
  --provider claude-code \
  --model haiku
```

### Via REST API

```bash
# Create job using claude-code provider
curl -X POST http://localhost:8000/jobs \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://github.com/login",
    "goal": "How to log in to GitHub",
    "provider": "claude-code",
    "model": "opus"
  }'
```

### Check availability via API

```bash
curl http://localhost:8000/providers
```

The `claude-code` entry includes an `available` flag and a `note`:

```json
{
  "providers": [
    {
      "name": "claude-code",
      "default_model": "sonnet",
      "available": true,
      "note": "Uses the installed Claude Code CLI — no API key required"
    }
  ]
}
```

If `available` is `false`, the note shows the install link.

### Comparison: `claude` vs `claude-code`

| | `claude` | `claude-code` |
|---|---|---|
| Backend | LiteLLM HTTP | `claude` CLI subprocess |
| Auth | `ANTHROPIC_API_KEY` in `.env` | `claude login` session |
| Models | Full model IDs | Aliases: `sonnet`, `opus`, `haiku` |
| Internet required | Yes (direct API) | Yes (CLI calls API) |
| Extra setup | Add env var | Install + login once |

---

## CLI Usage

### `docutrail run` — Full pipeline

```bash
docutrail run <URL> --goal "<what this guide explains>" [options]
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--goal / -g` | *(required)* | What the guide should document |
| `--provider / -p` | `gemini` | AI provider key |
| `--model / -m` | provider default | Override the model |
| `--screenshots / -s` | `false` | Capture PNG screenshots per step |
| `--docusaurus / -d` | — | Path to Docusaurus project root |
| `--output-only` | `false` | Print MDX to stdout, skip file writing |
| `--output-dir` | `./docutrail-output` | Directory for screenshots and history |

**Example — generate docs and write to Docusaurus:**

```bash
docutrail run https://github.com/login \
  --goal "How to log in to GitHub" \
  --provider gemini \
  --screenshots \
  --docusaurus ~/projects/my-docs-site
```

**Example — print MDX to stdout:**

```bash
docutrail run https://app.example.com/signup \
  --goal "How to create an account" \
  --provider claude \
  --output-only
```

**What happens when you run it:**

1. Launches headless Chromium and navigates to the URL
2. Strips noise elements (ads, banners, nav, footer) from DOM
3. Converts cleaned HTML to Markdown
4. Collects all visible interactive elements (buttons, inputs, links) via JavaScript
5. Sends the page context to the AI model
6. AI returns a structured JSON array of steps
7. Shows you a table of detected steps and asks for confirmation
8. Executes each step in the browser (click, fill, navigate, observe)
9. Captures before/after snapshots and optional screenshots
10. Generates MDX with frontmatter, admonitions, headings detail blocks
11. Enters the **interactive review loop**

---

### Interactive Review Loop

After MDX is generated you see a terminal preview and are asked:

```
Is the documentation correct? [y/N]
```

If **yes** → docs are saved.

If **no** → feedback menu:

```
What would you like to fix?
❯ Wrong steps detected — re-analyze with corrected goal
  Step description is wrong — edit a specific step
  Missing steps — add steps manually
  Wrong page was crawled — re-navigate to correct URL
  Step order is wrong — reorder steps
  Screenshots are wrong — re-capture specific steps
  Everything is wrong — start fresh
```

Each option triggers targeted fixes, then loops back to preview until you approve. Every change is saved to the revision history.

---

### `docutrail preview` — Extract and analyze only

Extracts the page and prints detected steps without executing anything or generating MDX. Useful for testing your goal phrasing before a full run.

```bash
docutrail preview https://app.example.com/login \
  --goal "How to log in" \
  --provider gemini
```

---

### `docutrail history` — View revision history

```bash
docutrail history <doc_id> --output-dir ./docutrail-output
```

Shows a table of every change made to a document — version number, timestamp, feedback type, affected steps, and a changes summary.

---

### `docutrail serve` — Start the REST API server

```bash
docutrail serve
# or with custom host/port:
docutrail serve --host 0.0.0.0 --port 8080
```

Interactive API docs available at: `http://localhost:8000/docs`

---

### `docutrail version`

```bash
docutrail version
# docutrail v0.1.0
```

---

## REST API Usage

The API is designed for headless/frontend integration. Instead of an interactive terminal loop, it pauses at `awaiting_feedback` so your client can inspect steps and submit corrections.

### Start the server

```bash
docutrail serve
# or
python -m docutrail.main serve
```

---

### `POST /jobs` — Create a job

```bash
curl -X POST http://localhost:8000/jobs \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://github.com/login",
    "goal": "How to log in to GitHub",
    "provider": "gemini",
    "screenshots": true,
    "docusaurus_path": "/path/to/docusaurus"
  }'
```

Response:

```json
{
  "job_id": "3f8a1c2d-...",
  "status": "pending"
}
```

Processing starts immediately in the background. The job moves through these statuses automatically:

```
pending → extracting → analyzing → running → generating → awaiting_feedback
```

If anything fails: `failed` (error stored on the job).

---

### `GET /jobs/{job_id}` — Poll job status

```bash
curl http://localhost:8000/jobs/3f8a1c2d-...
```

Response:

```json
{
  "job_id": "3f8a1c2d-...",
  "status": "awaiting_feedback",
  "url": "https://github.com/login",
  "goal": "How to log in to GitHub",
  "provider": "gemini",
  "model": "gemini/gemini-2.0-flash",
  "doc_id": "guide-3f8a1c2d",
  "error": null
}
```

---

### `GET /jobs/{job_id}/stream` — Real-time SSE progress stream

Connect before or after job creation — events are buffered and replayed from the beginning.

```bash
curl -N http://localhost:8000/jobs/3f8a1c2d-.../stream
```

Sample event stream:

```
event: progress
data: {"job_id":"3f8a1c2d","status":"extracting","message":"Launching browser and extracting DOM…"}

event: progress
data: {"job_id":"3f8a1c2d","status":"analyzing","message":"Detected 4 steps.","total_steps":4}

event: progress
data: {"job_id":"3f8a1c2d","status":"running","message":"Step 1/4: Click Sign In","step_number":1,"total_steps":4,"percent":25}

event: progress
data: {"job_id":"3f8a1c2d","status":"awaiting_feedback","message":"Documentation ready. Submit feedback or approve via POST /feedback."}

event: done
data: {"status":"awaiting_feedback"}
```

**JavaScript EventSource example:**

```javascript
const source = new EventSource('http://localhost:8000/jobs/3f8a1c2d-.../stream');

source.addEventListener('progress', (e) => {
  const event = JSON.parse(e.data);
  console.log(`[${event.status}] ${event.message}`);
  if (event.percent) updateProgressBar(event.percent);
});

source.addEventListener('done', () => source.close());
```

---

### `GET /jobs/{job_id}/steps` — Get detected steps

```bash
curl http://localhost:8000/jobs/3f8a1c2d-.../steps
```

```json
{
  "job_id": "3f8a1c2d-...",
  "steps": [
    {
      "step_number": 1,
      "title": "Navigate to Login Page",
      "description": "Open the GitHub login page in your browser.",
      "action": "Navigate to https://github.com/login",
      "selector": null,
      "input_value": null,
      "expected_outcome": "The login form appears",
      "action_type": "navigate"
    }
  ]
}
```

---

### `GET /jobs/{job_id}/mdx` — Get generated MDX

```bash
curl http://localhost:8000/jobs/3f8a1c2d-.../mdx
```

```json
{
  "job_id": "3f8a1c2d-...",
  "doc_id": "guide-3f8a1c2d",
  "mdx": "---\nid: guide-3f8a1c2d\ntitle: GitHub Login\n..."
}
```

---

### `POST /jobs/{job_id}/feedback` — Submit feedback

#### Approve and finalize

```bash
curl -X POST http://localhost:8000/jobs/3f8a1c2d-.../feedback \
  -H "Content-Type: application/json" \
  -d '{ "feedback_type": "approve" }'
```

If a `docusaurus_path` was provided when creating the job, this writes the MDX and screenshots to disk and updates `sidebars.js`.

---

#### Fix a wrong step description

```bash
curl -X POST http://localhost:8000/jobs/3f8a1c2d-.../feedback \
  -H "Content-Type: application/json" \
  -d '{
    "feedback_type": "Step description is wrong",
    "affected_step_numbers": [2],
    "user_input": "Step 2 should mention you can use either email or username"
  }'
```

---

#### Re-analyze with a corrected goal

```bash
curl -X POST http://localhost:8000/jobs/3f8a1c2d-.../feedback \
  -H "Content-Type: application/json" \
  -d '{
    "feedback_type": "Wrong steps detected",
    "new_goal": "How to log in using SSO",
    "user_input": "The steps should focus on the SSO option, not the password form"
  }'
```

---

#### Add a missing step

Provide step data as a JSON string in `user_input`:

```bash
curl -X POST http://localhost:8000/jobs/3f8a1c2d-.../feedback \
  -H "Content-Type: application/json" \
  -d '{
    "feedback_type": "Missing steps",
    "user_input": "{\"title\": \"Check your email\", \"description\": \"Open the verification email sent to your inbox.\", \"action\": \"Check your inbox for a verification link\", \"expected_outcome\": \"Verification email received\", \"action_type\": \"observe\", \"insert_after\": 2}"
  }'
```

---

#### Re-crawl a different URL

```bash
curl -X POST http://localhost:8000/jobs/3f8a1c2d-.../feedback \
  -H "Content-Type: application/json" \
  -d '{
    "feedback_type": "Wrong page",
    "new_url": "https://github.com/login?return_to=%2F"
  }'
```

---

#### Reorder steps

```bash
curl -X POST http://localhost:8000/jobs/3f8a1c2d-.../feedback \
  -H "Content-Type: application/json" \
  -d '{
    "feedback_type": "Step order is wrong",
    "affected_step_numbers": [2, 1, 3, 4]
  }'
```

---

#### Re-capture screenshots

```bash
curl -X POST http://localhost:8000/jobs/3f8a1c2d-.../feedback \
  -H "Content-Type: application/json" \
  -d '{
    "feedback_type": "Screenshots are wrong",
    "affected_step_numbers": [1, 3]
  }'
```

---

### `DELETE /jobs/{job_id}` — Remove a job

```bash
curl -X DELETE http://localhost:8000/jobs/3f8a1c2d-...
```

---

### `GET /health`

```bash
curl http://localhost:8000/health
# {"status":"ok"}
```

### `GET /providers`

```bash
curl http://localhost:8000/providers
```

```json
{
  "providers": [
    {"name": "openai",   "default_model": "gpt-4o-mini"},
    {"name": "claude",   "default_model": "claude-haiku-3-5-20241022"},
    {"name": "gemini",   "default_model": "gemini/gemini-2.0-flash"},
    {"name": "groq",     "default_model": "groq/llama-3.3-70b-versatile"},
    {"name": "mistral",  "default_model": "mistral/mistral-small-latest"}
  ]
}
```

---

## Docusaurus Integration

When you provide a `--docusaurus` path (CLI) or `docusaurus_path` (API), docutrail:

1. Writes the MDX file to `<root>/docs/<doc_id>.mdx`
2. Copies screenshots to `<root>/static/img/`
3. Patches `sidebars.js` to add the doc under a **Generated Guides** category

Your Docusaurus root must contain `docs/` and `sidebars.js` — standard for any Docusaurus v2/v3 project.

```
my-docs-site/
├── docs/
│   └── guide-abc123.mdx    ← written here
├── static/
│   └── img/
│       └── docutrail-step-1.png  ← screenshots copied here
└── sidebars.js             ← patched automatically
```

---

## Generated MDX Format

Each generated file includes:

```mdx
---
id: guide-abc123
title: GitHub Login
description: How to log in to GitHub
sidebar_label: GitHub Login
tags:
  - generated
  - docutrail
---

# GitHub Login

How to log in to GitHub

## Prerequisites

- Access to the application described in this guide.
- A modern web browser.

## Step 1: Navigate to Login Page

Open the GitHub login page in your browser.

:::tip Action

Navigate to https://github.com/login

:::

:::note Expected Result

The login form is displayed with username and password fields.

:::

<details>
<summary>Page headings at this step</summary>

- H1: Sign in to GitHub
- H2: New to GitHub?

</details>

![Step 1 screenshot](../static/img/docutrail-step-1.png)

---

*Generated by [docutrail](https://github.com/yourusername/docutrail)*
```

---

## Revision History

Every feedback cycle is tracked in a JSON file per document:

```
docutrail-output/
└── docutrail-guide-abc123-history.json
```

```json
{
  "doc_id": "guide-abc123",
  "url": "https://github.com/login",
  "goal": "How to log in to GitHub",
  "provider": "gemini",
  "revisions": [
    {
      "version": 1,
      "timestamp": "2026-04-29T10:00:00+00:00",
      "feedback_type": "initial",
      "changes_summary": "Initial documentation generated",
      "affected_steps": [1, 2, 3, 4]
    },
    {
      "version": 2,
      "timestamp": "2026-04-29T10:05:00+00:00",
      "feedback_type": "Step description patched",
      "changes_summary": "Edited steps [2]",
      "affected_steps": [2]
    }
  ]
}
```

View history in a Rich table:

```bash
docutrail history guide-abc123
```

---

## Project Structure

```
docutrail/
├── docutrail/
│   ├── __init__.py
│   ├── main.py                  # CLI entry point (Typer)
│   ├── models.py                # All shared Pydantic models
│   ├── api/
│   │   ├── server.py            # FastAPI app
│   │   ├── job_store.py         # In-memory async job store
│   │   ├── schemas.py           # API request/response schemas
│   │   └── routes/
│   │       ├── health.py        # GET /health, GET /providers
│   │       ├── jobs.py          # POST /jobs, GET /jobs/{id}, DELETE
│   │       ├── feedback.py      # POST /jobs/{id}/feedback
│   │       └── stream.py        # GET /jobs/{id}/stream (SSE)
│   └── core/
│       ├── extractor.py         # Playwright DOM extraction
│       ├── analyzer.py          # LiteLLM step detection
│       ├── flow_runner.py       # Step execution engine
│       ├── mdx_generator.py     # MDX builder + terminal preview
│       ├── docusaurus_writer.py # File writer + sidebar patcher
│       ├── review_loop.py       # Interactive CLI feedback loop
│       ├── patch_engine.py      # Revision history tracker
│       └── providers.py        # Provider → model map
├── requirements.txt
├── pyproject.toml
└── .env.example
```

---

## Error Handling

| Scenario | Behaviour |
|---|---|
| Playwright selector timeout | Step marked skipped, processing continues |
| Page load timeout | Retries once, then fails job |
| AI returns invalid JSON | Retries once with a stricter prompt, then fails |
| Missing API key | Exits immediately with the exact env var name |
| `claude-code` CLI not on PATH | Exits with install link and `claude login` reminder |
| `claude` CLI exits non-zero | Error message from stderr surfaced as `RuntimeError` |
| Missing Docusaurus path/structure | Fails with a clear path-specific message |
| Any API job exception | Job status set to `failed`, error stored on job |

---

## Development

Run the API server with auto-reload during development:

```bash
uvicorn docutrail.api.server:app --reload --port 8000
```

Run a quick import check across all modules:

```bash
python -c "
import ast, pathlib
for f in pathlib.Path('docutrail').rglob('*.py'):
    ast.parse(f.read_text())
print('All files OK')
"
```

---

## License

MIT
