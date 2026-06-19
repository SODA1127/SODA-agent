#!/usr/bin/env python3
"""
SODA-agent 자동 일일 개선 스크립트
매일 09:00 실행 — 개선 항목 분석 → 1개 구현 → 커밋/푸시 → 텔레그램 알림
"""

import os
import sys
import subprocess
import json
import urllib.request
import urllib.parse
from datetime import datetime
from pathlib import Path

REPO_DIR = Path(__file__).parent.parent.parent
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
MODEL = "claude-sonnet-4-6"


# ── Telegram ────────────────────────────────────────────────────────────────

def send_telegram(text: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[Telegram] 토큰 없음, 스킵")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown",
    }).encode()
    try:
        req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, timeout=10)
        print("[Telegram] 전송 완료")
    except Exception as e:
        print(f"[Telegram] 전송 실패: {e}")


# ── Claude API ───────────────────────────────────────────────────────────────

class APILimitError(Exception):
    def __init__(self, reset_date: str = ""):
        self.reset_date = reset_date
        super().__init__(f"API 한도 초과 (리셋: {reset_date})")


def call_claude(system: str, user: str) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    try:
        msg = client.messages.create(
            model=MODEL,
            max_tokens=4096,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return msg.content[0].text
    except anthropic.BadRequestError as e:
        body = str(e)
        if "usage limits" in body or "regain access" in body:
            import re
            m = re.search(r"on (\d{4}-\d{2}-\d{2})", body)
            reset = m.group(1) if m else "미정"
            raise APILimitError(reset)
        raise


# ── Codebase snapshot ────────────────────────────────────────────────────────

def snapshot_codebase() -> str:
    """핵심 파일 구조와 최근 변경사항 요약."""
    lines = []

    # 파일 트리
    result = subprocess.run(
        ["find", ".", "-name", "*.py", "-o", "-name", "*.md", "-o", "-name", "*.yaml",
         "-o", "-name", "*.sh"],
        capture_output=True, text=True, cwd=str(REPO_DIR)
    )
    files = [f for f in result.stdout.splitlines()
             if not any(x in f for x in [".git", "__pycache__", "venv", "node_modules"])]
    lines.append("## 파일 목록\n" + "\n".join(sorted(files)))

    # 최근 커밋 5개
    log = subprocess.run(
        ["git", "log", "--oneline", "-10"],
        capture_output=True, text=True, cwd=str(REPO_DIR)
    ).stdout
    lines.append(f"\n## 최근 커밋\n{log}")

    # 오늘 일지
    today = datetime.now().strftime("%Y-%m-%d")
    journal_path = REPO_DIR / "docs" / "journal" / f"{today}.md"
    if journal_path.exists():
        lines.append(f"\n## 오늘 일지\n{journal_path.read_text()[:2000]}")

    # AGENTS.md 요약
    agents_md = REPO_DIR / "AGENTS.md"
    if agents_md.exists():
        lines.append(f"\n## AGENTS.md (일부)\n{agents_md.read_text()[:1500]}")

    return "\n".join(lines)


# ── Improvement analysis ─────────────────────────────────────────────────────

def analyze_improvements(snapshot: str) -> list[dict]:
    """Claude에게 개선 항목 5개 제안 요청."""
    system = """You are a senior software architect reviewing a Python agent framework called SODA-agent.
Analyze the codebase and suggest concrete, small improvements.

Each improvement must be:
- Implementable in under 50 lines of code
- Self-contained (no external dependencies beyond what's installed)
- Genuinely useful (not cosmetic)

Respond ONLY as valid JSON array:
[
  {"id": 1, "title": "...", "file": "path/to/file.py", "description": "what to add/change", "difficulty": "easy|medium"},
  ...
]
Suggest exactly 5 improvements."""

    response = call_claude(system, f"SODA-agent codebase:\n\n{snapshot}")

    # JSON 추출
    start = response.find("[")
    end = response.rfind("]") + 1
    if start == -1 or end == 0:
        return []
    try:
        return json.loads(response[start:end])
    except json.JSONDecodeError:
        return []


# ── Implement improvement ────────────────────────────────────────────────────

def implement_improvement(item: dict, snapshot: str) -> tuple[bool, str]:
    """선택된 개선 항목을 Claude가 직접 구현."""
    target_file = REPO_DIR / item["file"]

    existing = ""
    if target_file.exists():
        existing = f"\nExisting file content:\n```python\n{target_file.read_text()[:3000]}\n```"

    system = """You are implementing a specific improvement to a Python codebase.
Output ONLY the complete new file content — no explanation, no markdown fences, no commentary.
The output will be written directly to the file."""

    prompt = f"""Implement this improvement:
Title: {item['title']}
File: {item['file']}
Description: {item['description']}
{existing}

Codebase context:
{snapshot[:3000]}

Output the complete file content only."""

    new_content = call_claude(system, prompt)

    # 마크다운 코드 블록 제거
    if new_content.startswith("```"):
        lines = new_content.splitlines()
        new_content = "\n".join(lines[1:-1] if lines[-1] == "```" else lines[1:])

    try:
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text(new_content, encoding="utf-8")
        return True, new_content
    except Exception as e:
        return False, str(e)


# ── Git ──────────────────────────────────────────────────────────────────────

def git_commit_push(title: str, file_path: str) -> bool:
    try:
        subprocess.run(["git", "add", file_path], cwd=str(REPO_DIR), check=True)
        subprocess.run(
            ["git", "commit", "-m", f"improve: {title}\n\nCo-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>"],
            cwd=str(REPO_DIR), check=True
        )
        subprocess.run(["git", "push", "origin", "main"], cwd=str(REPO_DIR), check=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Git 실패: {e}")
        return False


# ── Journal ──────────────────────────────────────────────────────────────────

def write_journal(items: list[dict], implemented: dict, success: bool):
    sys.path.insert(0, str(REPO_DIR))
    from core.journal import Journal
    j = Journal(REPO_DIR)
    all_titles = "\n".join(f"- [{i['difficulty']}] {i['title']}" for i in items)
    j.write_note(f"일일 개선 분석 — {len(items)}개 항목 도출:\n{all_titles}", tag="🔍")
    if implemented:
        j.write_lesson(
            title=implemented["title"],
            context=f"자동 개선 루틴 — {implemented['file']}",
            lesson=implemented["description"],
            action="다음 실행 시 추가 개선 항목 선택"
        )


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    today = datetime.now().strftime("%m/%d")
    print(f"[{datetime.now()}] SODA-agent 자동 개선 시작")

    # 1. 코드베이스 분석
    print("📊 코드베이스 스냅샷 생성...")
    snapshot = snapshot_codebase()

    # 2. 개선 항목 도출
    print("🤔 개선 항목 분석 중...")
    try:
        items = analyze_improvements(snapshot)
    except APILimitError as e:
        msg = (
            f"⏳ *SODA-agent 자동 개선* ({today})\n\n"
            f"Claude API 한도 초과 — {e.reset_date}에 리셋됩니다.\n"
            f"오늘 개선은 건너뜁니다."
        )
        send_telegram(msg)
        print(msg)
        return

    if not items:
        msg = f"⚠️ SODA-agent 개선 분석 실패 ({today})"
        send_telegram(msg)
        return

    # 3. easy 항목 우선 선택
    easy = [i for i in items if i.get("difficulty") == "easy"]
    chosen = easy[0] if easy else items[0]

    # 4. 구현
    print(f"⚙️ 구현 중: {chosen['title']}")
    success, _ = implement_improvement(chosen, snapshot)

    # 5. 커밋 & 푸시
    pushed = False
    if success:
        pushed = git_commit_push(chosen["title"], chosen["file"])

    # 6. 일지 작성
    write_journal(items, chosen, success and pushed)

    # 7. 텔레그램 알림
    items_text = "\n".join(f"  {i+1}. [{it['difficulty']}] {it['title']}" for i, it in enumerate(items))
    status = "✅ 구현 완료" if (success and pushed) else "⚠️ 구현 실패"

    msg = (
        f"🤖 *SODA-agent 일일 개선* ({today})\n\n"
        f"*오늘 개선된 항목:*\n"
        f"→ `{chosen['title']}`\n"
        f"→ 파일: `{chosen['file']}`\n"
        f"→ {status}\n\n"
        f"*전체 후보 목록:*\n{items_text}"
    )
    send_telegram(msg)
    print(msg)


if __name__ == "__main__":
    main()
