# SODA-agent 🥤

SODA-agent is a modular, multi-agent framework designed to grow with your engineering needs. It implements a **Harness-based approach** for long-running engineering tasks and a **modular skill ecosystem**.

## 🚀 Key Features

- **Multi-Agent Harness**: Uses Planner, Generator, and Evaluator agents powered by local LLMs (e.g., Qwen-Coder via LM Studio).
- **Modular Skills**: A professional full-stack engineering team:
  - **Android**: SkyDoves Roadmap KR standards (Compose, Hilt, Coroutines).
  - **iOS**: Native Swift & SwiftUI development.
  - **Backend (NestJS Expert)**: Modular architecture, Prisma, DTO validation.
  - **Frontend (React Expert)**: Next.js App Router, RSC, TanStack Query.
  - **DevOps**: CI/CD (GitHub Actions), K8s, Terraform.
  - **General**: Git management and Documentation.
- **Harness Engineering**: Inspired by Anthropic's design for reliable, long-running agent apps.

## 🏗 Architecture

### The Harness
The core `Harness` orchestrates three specialized agents:
- **Planner**: Maps out the technical approach.
- **Generator**: Performs the actual coding/tool execution.
- **Evaluator**: Checks for regressions and ensures the "Sprint Contract" is met.

### Skills
Skills are isolated directories containing:
- `SKILL.md`: System instructions for the LLM.
- `config.yaml`: the skill manifest (`core/skill_manifest.py`): `id` (its path under
  `skills/`), `profile` (permission ceiling), `output` (`diff` or `report`), `tools`,
  trusted `verify` commands, `backend`, `sandbox_writes` (build caches like `~/.gradle`),
  `extends` (parent skill). Check every skill with `python cli.py skills validate`.

## 🛠 Getting Started

1. **Install dependencies**:
   ```bash
   pip install pyyaml
   ```

2. **List available skills**:
   ```bash
   python cli.py list
   ```

3. **Run a task**:
   ```bash
   python cli.py run --skill code-review --goal "Review the app module's ViewModel"
   ```

4. **Workflows** (`workflows/<id>.yaml`: `shell`, `notify`, `sprint` steps):
   ```bash
   python cli.py workflow list
   python cli.py workflow run daily-economy-briefing
   ```
   Shell steps run unattended through the permission gate (profile `full`) but
   **without the OS sandbox**, because the jobs need the network. Logs go to
   `logs/workflows/<run-id>.jsonl`.

5. **Run a sprint on a git repo** (the agent edits real files with tools):
   ```bash
   python cli.py run --skill general --goal "Add add() and a test" --repo ~/code/myapp \
       [--profile workspace-write|read-only|full] [--backend lm_studio|claude|gemini] \
       [--model NAME] [--max-rounds 30] [--interactive] [--no-sandbox]
   ```
   Each sprint runs in its own git worktree (`.soda-worktrees/<id>`, branch `soda/<id>`).
   The Generator uses the tool loop; the Evaluator first runs measured sensors (diff,
   verify commands, forbidden patterns, syntax) and only then asks the LLM to judge
   the real diff. A passed sprint leaves a committed branch and prints its diff stat;
   a failed one is removed. Your working tree is never touched.

   Safety layers: permission gate (allowlist; unattended runs deny anything that
   needs approval, `--interactive` asks on the console) → macOS `sandbox-exec`
   (no network, writes only in the worktree and a per-sprint temp dir; `--no-sandbox` only with
   `--profile full`) → worktree isolation.

6. **Editors and other agents (MCP / ACP)** — `core/protocols/`, stdio, logs on stderr:
   - **soda-acp** — the tool loop as an [ACP](https://agentclientprotocol.com) agent. Zed
     (`settings.json`):
     ```json
     "agent_servers": {
       "SODA": {
         "command": "/path/to/SODA-agent/bin/soda-acp",
         "args": [],
         "env": { "SODA_BACKEND": "lm_studio", "SODA_PROFILE": "workspace-write" }
       }
     }
     ```
     A session works directly in the project directory (no worktree, no planner/judge)
     with the sandbox on. Tool calls that need approval show up as Zed permission
     prompts (no answer in 120 s = deny).
   - **soda-mcp** — the built-in tools (`shell`, `read_file`, `str_replace`, `rg`,
     `tree`, `todo`) as an MCP server for the directory it starts in. Claude Code:
     ```bash
     claude mcp add soda -e SODA_PROFILE=workspace-write -- /path/to/SODA-agent/bin/soda-mcp
     ```
     Unattended: anything the gate would ask about is denied.
   - Same as `python cli.py acp` / `python cli.py mcp`. Settings: `SODA_PROFILE`,
     `SODA_SANDBOX=0` (only with `full`), `SODA_BACKEND`/`SODA_MODEL` (acp),
     `SODA_AUDIT_LOG`, `SODA_LOG_LEVEL`, `SODA_ACP_ROOTS` (acp: colon-separated
     absolute dirs a session `cwd` must be inside; unset = any directory. The runner
     that launches soda-acp sets it).
   - Skills can list `mcp_servers:`; repo sprints offer their tools as
     `<server>__<tool>`. **MCP servers run outside the OS sandbox**, so sprints start
     them only under profile `full`. They run with cwd `/` (never the worktree), and
     each command is resolved to an absolute path once, at start; restarts run the
     same file.

## 🤖 Claude Code

`claude/CLAUDE.md` brings this harness (Sprint Contract → build → measured verify, permission
profiles, `docs/` knowledge, domain skills) to every Claude Code session. On each machine, put
the repo's location and an import in `~/.claude/CLAUDE.md`:

```markdown
SODA-agent 저장소 위치: /path/to/SODA-agent

@/path/to/SODA-agent/claude/CLAUDE.md
```

## 🧪 Running Tests

```bash
python3 -m pytest tests/ -q
```

### Test Coverage

| Module | Tests | Description |
|--------|-------|-------------|
| `result.py` | 8 | `TypedResult.ok/fail`, `unwrap()`, `unwrap_or()`, `unwrap_or_raise()` |
| `evaluator.py` | 6 | `EvaluationResult`, `_parse()` with valid/invalid/empty/junk input |
| `planner.py` | 3 | `SprintContract` defaults, full construction, status changes |
| `config.py` | 5 | `HarnessConfig` defaults, custom, valid/invalid backends, case sensitivity |
| `base.py` | 5 | `BaseAgent`, `ContextWindowExceededError`, decorators |
| `harness.py` | 4 | `SprintResult`, `HarnessState` enum, Harness initialization |
| `skill_manager.py` | 6 | `SkillManager` discover, get, config/MD loading |

## 🤝 Contributing Skills
Check the [Implementation Plan](./implementation_plan.md) for the skill definition standard.
