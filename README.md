# NOVA AI Assistant

A local-first futuristic desktop AI assistant for Windows.

## Stack

- Python
- PySide6 / Qt
- OpenCode CLI for the AI backend (free `opencode/beam-free` model by default;
  no LM Studio, Ollama, or paid API keys required)
- MySQL memory (SQLite fallback) - see SETUP_MYSQL.md
- psutil system monitoring
- sounddevice + SpeechRecognition for optional microphone input
- pyttsx3 for optional offline TTS
- pynput for optional mouse/keyboard automation
- n8n Community Edition (self-hosted, http://localhost:5678) for workflow automation

## Model

NOVA is driven by the [OpenCode CLI](https://opencode.ai) through a Python
subprocess and supports **multiple AI providers** with dynamic model
selection. Authentication for connected providers (ChatGPT, Gemini, Claude,
...) is handled entirely by OpenCode's own auth system (`opencode auth`);
NOVA never stores passwords or API tokens.

### Available providers

Models are discovered automatically from `opencode models` and grouped by
provider:

- **OpenCode CLI** (`opencode/`) — free local-first models (default)
- **OpenAI / ChatGPT** (`openai/`) — your connected subscription (paid)
- **Google Gemini** (`google/`) — free tier + paid
- **Anthropic Claude** (`anthropic/`) — paid
- **Ollama (Local)** (`ollama/`) — free local models
- **OpenRouter** (`openrouter/`) — mixed free/paid

### Choosing a model

Open **SETTINGS** in NOVA's console to pick a provider and model from the
models OpenCode advertises. The choice is saved locally to
`nova_settings.json` (provider + model only — no secrets).

- NOVA auto-selects a **free** model at startup if you have no saved
  preference.
- NOVA never automatically switches to a paid API model — you choose
  explicitly.
- If you hit a rate limit, NOVA tells you and you can switch models in
  SETTINGS.

Use the **Test connection** button in SETTINGS to verify OpenCode is
installed and reachable (this never consumes model quota).

OpenCode detects available models automatically at startup; NOVA reports the
CLI installation status ("OPENCODE NOT INSTALLED / ONLINE / OFFLINE") in its
status bar so you can tell CLI installation apart from AI service availability.

## Database

NOVA stores everything in MySQL so you can inspect it in MySQL Workbench:
users, conversations, messages, memories, tasks, tool_logs.

Set your password in `mysql_config.py`, then run:

    python setup_database.py

Full instructions: **SETUP_MYSQL.md**

## Run

1. Install Python 3.11+.
2. Install the [OpenCode CLI](https://opencode.ai) and make sure `opencode` is
   on your system PATH (run `opencode --version` to verify). NOVA works with
   the free `opencode/beam-free` model - no paid API keys, LM Studio, or
   Ollama required.
3. (Optional) Install and start [n8n](https://n8n.io/) locally for workflow
   automation: `n8n start` (default port 5678).
4. Open PowerShell in this folder.
5. Create a virtual environment:
   `python -m venv .venv`
6. Activate it:
   `.venv\Scripts\Activate.ps1`
7. Install packages:
   `pip install -r requirements.txt`
8. Create the database:
   `python setup_database.py`
9. Run:
   `python main.py`

Or just double-click `run_nova.bat`, which does all of the above.

## Features

- Black/cyan futuristic HUD interface
- Animated AI core
- Live CPU/RAM/GPU monitoring
- OpenCode CLI chat with structured JSON responses (async, never freezes the UI)
- SQLite conversation memory
- Voice input button
- Offline text-to-speech
- Safe PC tools: open apps, system info, screenshot, list files
- Human approval before any restricted/destructive operation (shell, file edits,
  git push, ...) - never automatic
- Execution logs written to `nova_opencode.log`
- Configurable timeout, cancellation, and clear error messages
- Generated UI sound effects
- Keyboard shortcut: Ctrl+Shift+Space toggles listening
- n8n webhook-based workflow automation (local, http://localhost:5678)
- Nine specialized AI agents with configurable provider/model
- Agent Management and Automation Workflow UI sections
- Execution logs written to `nova_n8n.log`

## Security & human approval

OpenCode runs as a subprocess and can request powerful operations (shell
commands, file writes/edits, git push, ...). NOVA never runs these
automatically:

1. As soon as the model requests a restricted operation, NOVA terminates the
   subprocess *before* the operation completes.
2. A modal dialog asks you to Allow or Deny, showing the tool and command.
3. On Allow, NOVA resumes the same OpenCode session (`--session`); on Deny it
   explains the refusal.
4. Destructive shell commands (`rm`, `del`, `format`, `git push`, `shutdown`,
   ...) are hard-disabled and cannot be approved.
5. Shell tool use is disabled by default (`OPENCODE_ALLOW_SHELL_TOOL = False`).

All execution decisions are logged to `nova_opencode.log` and to the
`tool_logs` table.

## n8n Workflow Automation & Multi-Agent System (v3.2.0)

NOVA integrates with a self-hosted [n8n Community Edition](https://n8n.io/)
instance running locally at `http://localhost:5678`.  Communication is via
HTTP webhooks - NOVA POSTs task payloads to n8n workflow webhooks and
receives structured results back.

### n8n setup

1. Install n8n: `npm install -g n8n` (or via Docker)
2. Start it locally: `n8n start`
3. Verify it's reachable: open `http://localhost:5678` in your browser
4. In NOVA, click **AUTOMATION** and use **Test connection** / **Test Webhook Echo**

### Security

- n8n API keys and webhook secrets are held in memory only - never written
  to disk and never included in execution logs (`nova_n8n.log`).
- NOVA does NOT expose n8n publicly by default.
- n8n credentials are never stored in `nova_settings.json` or `nova_agents.json`.

### Multi-Agent System

NOVA includes nine configurable specialized AI agents:

| Agent | Role |
|-------|------|
| Project Manager | Project coordination & task decomposition |
| System Analyst | Requirements & architecture analysis |
| UI/UX Designer | User experience & interface design |
| Software Developer | Implementation recommendations |
| Database Engineer | Data modeling & query review |
| Software Tester | Test scenario generation |
| Security Engineer | Security review & hardening |
| Documentation Writer | Technical documentation & reporting |
| DevOps Engineer | Deployment & CI/CD review |

Each agent has configurable instructions, responsibilities, AI provider, and
model.  Manage them via the **AGENTS** button.  Agents run sequentially by
default, passing structured results between each other.

### Read-only software engineering workflow

The initial multi-agent workflow (System Analyst → Software Developer →
Software Tester → Documentation Writer) analyses a selected project directory
read-only and produces a consolidated report.  No project files are modified
without explicit human approval.

### Cost protection

- NOVA auto-selects free models only; never auto-switches to paid API models.
- Connected providers (ChatGPT, Gemini, Claude) use OpenCode's own auth.
- Confirmation is required before any potentially billable model execution.
- Rate limits and unavailable models are handled gracefully.

## Important

This is an advanced working foundation, not movie-level AGI. The agent only has the tools explicitly implemented in `tools.py`.

## What's new in 2.0

- MySQL backend with a 6-table relational schema (+ `v_chat_history` view)
- Automatic SQLite fallback if MySQL is unreachable, so NOVA always starts
- Memories now have `memory_type` and `importance` (1-10); context is built
  from the highest-importance memories first
- Every tool run is recorded in `tasks` and `tool_logs`, including ones
  blocked by SAFE MODE
- New tools: `recall`, `db_stats`
- New DATABASE button showing live row counts and recent tool activity
- Conversations are titled from your first message
- Ollama model auto-resolution with a clear error if the model is missing
