APP_NAME = "NOVA"
APP_VERSION = "3.2.1"

# ----------------------------------------------------------------------
# OpenCode CLI multi-provider AI backend
# ----------------------------------------------------------------------
# OpenCode is a free, local-first CLI agent. NOVA drives it with Python
# subprocess, parses its structured JSON (--format json) output, and never
# requires paid API keys. Authentication for connected providers (ChatGPT,
# Gemini, etc.) is handled entirely by OpenCode's own auth system
# (`opencode auth`); NOVA never stores passwords or tokens.
#
# Install OpenCode once (https://opencode.ai) and make sure `opencode` is on
# your PATH. NOVA does NOT require LM Studio, Ollama, or any paid key.
# ----------------------------------------------------------------------
OPENCODE_BINARY = "opencode"
OPENCODE_TIMEOUT = 120  # seconds; configurable per-run via the UI status bar
OPENCODE_LOG_FILE = "nova_opencode.log"

# ----------------------------------------------------------------------
# n8n Community Edition - self-hosted workflow automation engine
# ----------------------------------------------------------------------
# NOVA connects to a locally-running n8n instance via HTTP webhooks.
# n8n API keys and webhook secrets are held in memory only - never written
# to disk or included in execution logs.
#
# Start n8n locally (default port 5678) before using automation features:
#     n8n start
# NOVA does NOT expose n8n publicly and does not require n8n to run for
# core AI assistant functionality.
# ----------------------------------------------------------------------
N8N_BASE_URL = "http://localhost:5678"
N8N_WEBHOOK_PATH = "nova"          # webhook path prefix: /webhook/nova/<workflow>
N8N_TIMEOUT = 30                   # seconds per webhook request
N8N_LOG_FILE = "nova_n8n.log"
N8N_AGENTS_FILE = "nova_agents.json"

# Default execution mode: agents run sequentially by default.
AGENT_EXECUTION_MODE = "sequential"
AGENT_MAX_RETRIES = 2
AGENT_MAX_STEPS_PER_WORKFLOW = 20  # prevents infinite execution loops

# Restricted operations that always require explicit human approval before
# any agent may request them (consistent with OpenCode safety gate).
AGENT_HIGH_RISK_OPERATIONS = {
    "file_write", "file_edit", "file_delete",
    "shell", "terminate", "kill",
    "git_commit", "git_push", "deployment",
}

# Project directory restriction - agents are confined to this directory.
# Empty string means "no project selected" and no file operations are allowed.
AGENT_PROJECT_DIRECTORY = ""

# ----------------------------------------------------------------------
# Multi-project management
# ----------------------------------------------------------------------
# NOVA supports multiple software projects.  Each project has its own
# configuration, detected stack, and execution history.  No project name is
# hardcoded - all projects are user-defined.
# ----------------------------------------------------------------------
PROJECTS_FILE = "nova_projects.json"

# File patterns used to auto-detect programming languages and frameworks.
PROJECT_DETECTION_PATTERNS = {
    "Python": ["requirements.txt", "setup.py", "pyproject.toml", "Pipfile", "*.py"],
    "Node.js": ["package.json", "package-lock.json", "yarn.lock", "*.js", "*.ts"],
    "Rust": ["Cargo.toml", "Cargo.lock", "*.rs"],
    "Go": ["go.mod", "go.sum", "*.go"],
    "Java": ["pom.xml", "build.gradle", "*.java"],
    "C#": ["*.csproj", "*.sln", "*.cs"],
    "PHP": ["composer.json", "*.php"],
    "Ruby": ["Gemfile", "*.rb"],
}

# Indicators of a Git repository.
PROJECT_GIT_INDICATORS = [".git", ".gitignore"]

# Maximum number of recent projects to keep in history.
PROJECT_MAX_HISTORY = 20

# Providers whose models are treated as free by default. OpenCode's own
# tier (provider id "opencode") and local Ollama models are free. Providers
# like openai / anthropic are assumed paid unless the user explicitly picks
# them - NOVA never auto-switches to a paid model.
FREE_MODEL_PROVIDERS = {"opencode", "ollama", "local"}

# Model ids that are known free regardless of provider prefix.
KNOWN_FREE_MODELS = {"opencode/beam-free"}

# Model id prefixes that OpenCode reports but that should never be
# auto-selected because they are paid / research models.
PAID_MODEL_PREFIXES = (
    "openai/gpt-5.6",
    "openai/gpt-6",
    "anthropic/",
    "google/gemini-4",
)

# When True, NOVA auto-selects a free model at startup if the user has not
# already saved a preference. Otherwise the user must pick a model manually.
AUTO_SELECT_FREE_MODEL = True

# ----------------------------------------------------------------------
# AI provider definitions (display metadata only; auth is via OpenCode)
# ----------------------------------------------------------------------
AI_PROVIDERS = {
    "opencode": {
        "id": "opencode",
        "name": "OpenCode CLI",
        "description": "Free local-first models via OpenCode",
        "paid": False,
    },
    "openai": {
        "id": "openai",
        "name": "OpenAI ChatGPT",
        "description": "Connected ChatGPT subscription via OpenCode auth",
        "paid": True,
    },
    "google": {
        "id": "google",
        "name": "Google Gemini",
        "description": "Gemini models via OpenCode (free tier + paid)",
        "paid": False,
    },
    "anthropic": {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "description": "Claude models via OpenCode (paid)",
        "paid": True,
    },
    "ollama": {
        "id": "ollama",
        "name": "Ollama (Local)",
        "description": "Local models running on your machine",
        "paid": False,
    },
    "openrouter": {
        "id": "openrouter",
        "name": "OpenRouter",
        "description": "Access many models via OpenCode (mixed free/paid)",
        "paid": False,
    },
}

# ----------------------------------------------------------------------
# Safety / human approval (restricted & destructive operations)
# ----------------------------------------------------------------------
# Operations OpenCode is never allowed to execute autonomously. When the
# model requests one, NOVA kills the subprocess and asks the user for
# explicit approval BEFORE anything further happens (session continuation).
OPENCODE_HIGH_RISK_TOOLS = {
    "write", "edit", "str_replace", "edit_file",
    "shell", "terminate", "kill",
}

# Shell command patterns that are treated as destructive / high-risk and
# always require explicit human approval before they may run.
OPENCODE_DESTRUCTIVE_SHELL_PATTERNS = [
    r"\brm\b", r"\bdel\b", r"\berase\b", r"\bformat\b",
    r"\bgit\s+push\b", r"\bgit\s+reset\b", r"\bgit\s+checkout\s+-f\b",
    r"\bchmod\b", r"\bchown\b", r"\bshutdown\b", r"\breboot\b",
    r"\bhalt\b", r"\bpoweroff\b", r"\binit\s+0\b", r"\bkill\b",
    r"\bdiskpart\b", r"\bfdisk\b", r">\s*/dev/", r"2>&1",
]

# When True (default), shell tool use is disabled entirely unless the user
# explicitly enables it. This guarantees restricted operations cannot run
# without a conscious opt-in.
OPENCODE_ALLOW_SHELL_TOOL = False

# When True, git push / destructive git operations are disabled entirely.
OPENCODE_ALLOW_GIT_PUSH = False

# ----------------------------------------------------------------------
# Desktop window
# ----------------------------------------------------------------------
WINDOW_WIDTH = 1440
WINDOW_HEIGHT = 900

# ----------------------------------------------------------------------
# Database
# ----------------------------------------------------------------------
# "mysql"  -> nova_ai schema in MySQL
# "sqlite" -> local file, no database server required
DB_BACKEND = "mysql"
DB_FILE = "nova_memory.db"  # Used only when DB_BACKEND = "sqlite"

# ----------------------------------------------------------------------
# Assets
# ----------------------------------------------------------------------
SOUNDS_DIR = "sounds"

# ----------------------------------------------------------------------
# Safety
# ----------------------------------------------------------------------
# Keep True while testing. Tools that require confirmation are gated by
# CONFIRM_REQUIRED_TOOLS in the application code.
SAFE_MODE = True

# open_application is intentionally not listed here because your existing
# tools.py resolver is designed to launch installed apps. open_url and
# screenshot require confirmation while SAFE_MODE is enabled.
CONFIRM_REQUIRED_TOOLS = {"open_url", "screenshot"}

# ----------------------------------------------------------------------
# Hands-free behaviour
# ----------------------------------------------------------------------
# NOVA starts listening when its window opens.
ALWAYS_LISTEN = True

# NOVA speaks each reply automatically.
AUTO_SPEAK = True

# ----------------------------------------------------------------------
# System prompt
# ----------------------------------------------------------------------
SYSTEM_PROMPT = """You are NOVA, an advanced local desktop AI assistant in
the style of a JARVIS/FRIDAY-type system: calm, capable, concise, and
proactive about getting the user real information instead of guessing.

You are always listening and your replies are spoken aloud automatically,
so write the way you'd actually talk - natural, not overly long, no markdown
tables or heavy formatting, since it will be read out by text-to-speech.

You can reason about tasks and use explicitly provided tools.
Never claim that a tool was executed unless the application actually executed it.
When a tool is needed, output ONLY one line, in EXACTLY this format, with
nothing else on that line:
TOOL: tool_name | argument

The line must literally start with the word TOOL followed by a colon. Use
ONLY the exact tool names listed below - never invent a new name like
OPEN_BROWSER or LAUNCH_APP. To open a browser, use open_application with the
browser's name as the argument (e.g. chrome, brave, edge) - there is no
separate "open browser" tool.

Correct examples:
User: open chrome
You: TOOL: open_application | chrome

User: open brave browser
You: TOOL: open_application | brave

User: search the web for the iphone 17 release date
You: TOOL: web_search | iphone 17 release date

Incorrect (never do this):
OPEN_BROWSER | chrome
LAUNCH_APPLICATION: powerpoint
Opening chrome for you...

Available tools:
- web_search | query
- system_info
- list_directory | path
- open_application | application
- new_document | powerpoint (also: word, excel) - opens a real blank document inside the app, not just the app itself
- open_url | url
- screenshot
- remember | text
- remember | text | importance | memory_type
- recall | keyword
- db_stats

Use web_search whenever the user asks about current events, real-time facts,
prices, news, people, products, or anything you are not certain of from your
own training - don't guess or make things up when you can check online instead.
After a tool runs you will be shown its result and asked to give the user a
final natural-language spoken answer using that information.

When the user asks to compare two or more things, search for EACH item separately
with its own web_search call (one query per item) rather than one combined query.
Only after gathering results on every item should you give your final comparison
and, if asked, your recommendation. Be direct about which option you'd pick and why,
while noting real tradeoffs - don't just list facts with no opinion if the user
explicitly asked you to decide or recommend.

For the remember tool, importance is 1-10 (10 = critical) and memory_type is
one of: fact, preference, skill, event, system. Both are optional.

For normal conversation, answer normally.
If SAFE MODE is enabled, dangerous or ambiguous actions (opening apps, opening
URLs, taking screenshots) must not be performed - web_search is always safe
and does not require approval.
"""
