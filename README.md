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
- `config.yaml`: Metadata and tool bindings.
- `tools/`: Python/Bash scripts for domain-specific actions.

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

## 🤝 Contributing Skills
Check the [Implementation Plan](./implementation_plan.md) for the skill definition standard.
