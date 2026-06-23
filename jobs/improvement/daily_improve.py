#!/usr/bin/env python3
"""
SODA-agent 자동 일일 개선 스크립트
매일 09:00 실행:
  1. 코드베이스 분석 → 후보 5개 텔레그램 전송
  2. 30분 대기 — 사용자가 번호로 답장하면 해당 항목 구현
  3. 답장 없으면 자동으로 1번(easy) 구현
  4. 완료 후 텔레그램 결과 전송 + 커밋/푸시
"""
from __future__ import annotations

import ssl
ssl._create_default_https_context = ssl._create_unverified_context

import logging
import os
import sys
import subprocess
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

REPO_DIR = Path(__file__).parent.parent.parent
WAIT_MINUTES = 30  # 사용자 답장 대기 시간


def _load_env():
    env_path = Path(__file__).parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip())

_load_env()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")


# ── Telegram ─────────────────────────────────────────────────────────────────

def _tg(method: str, json_body: dict = None, **params) -> dict:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    if json_body is not None:
        body = json.dumps(json_body).encode()
        req = urllib.request.Request(url, data=body,
                                     headers={"Content-Type": "application/json"})
    else:
        body = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(url, data=body)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except Exception as e:
        logger.warning("[Telegram/%s] 실패: %s", method, e)
        return {}

def send_telegram(text: str):
    if not TELEGRAM_BOT_TOKEN:
        logger.warning("[Telegram] 토큰 없음")
        return
    result = _tg("sendMessage", chat_id=TELEGRAM_CHAT_ID, text=text, parse_mode="Markdown")
    if result.get("ok"):
        logger.info("[Telegram] 전송 완료")

def send_with_buttons(text: str, items: list[dict]) -> int:
    """인라인 키보드 버튼으로 후보 목록 전송. callback_query는 openclaw가 가로채지 않음."""
    keyboard = [[{"text": f"{i+1}. {it['title'][:35]}", "callback_data": str(i+1)}]
                for i, it in enumerate(items)]
    result = _tg("sendMessage", json_body={
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown",
        "reply_markup": {"inline_keyboard": keyboard},
    })
    msg = result.get("result", {})
    logger.info("[Telegram] 버튼 메시지 전송: message_id=%s", msg.get('message_id'))
    return msg.get("message_id", 0)

def answer_callback(callback_query_id: str):
    _tg("answerCallbackQuery", callback_query_id=callback_query_id)

def wait_for_button(timeout_sec: int = WAIT_MINUTES * 60) -> str | None:
    """callback_query(버튼 탭)만 polling — openclaw message 이벤트와 충돌 없음."""
    # 현재 update_id 이후 것만 받기
    latest = _tg("getUpdates", offset=-1, limit=1)
    updates = latest.get("result", [])
    offset = (updates[-1]["update_id"] + 1) if updates else 0

    deadline = time.time() + timeout_sec
    logger.info("[Telegram] 버튼 탭 대기 중 (%d분)...", WAIT_MINUTES)

    while time.time() < deadline:
        remaining = int(deadline - time.time())
        poll_timeout = min(30, remaining)
        if poll_timeout <= 0:
            break

        result = _tg("getUpdates", offset=offset, timeout=poll_timeout,
                     allowed_updates=json.dumps(["callback_query"]))
        for update in result.get("result", []):
            offset = update["update_id"] + 1
            cq = update.get("callback_query", {})
            if str(cq.get("from", {}).get("id", "")) == str(TELEGRAM_CHAT_ID) or \
               str(cq.get("message", {}).get("chat", {}).get("id", "")) == str(TELEGRAM_CHAT_ID):
                answer_callback(cq["id"])
                return cq.get("data")

    return None

def get_latest_update_id() -> int:
    result = _tg("getUpdates", offset=-1, limit=1)
    updates = result.get("result", [])
    return updates[-1]["update_id"] if updates else 0


# ── Claude CLI ────────────────────────────────────────────────────────────────

def call_claude(system: str, user: str) -> str:
    try:
        # stdin=subprocess.DEVNULL를 추가하여 Warning: no stdin data... 경고와 3초 대기를 회피합니다.
        result = subprocess.run(
            ["claude", "-p", f"{system}\n\n{user}", "--output-format", "text"],
            capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL
        )
        if result.returncode == 0 and "session limit" not in result.stderr and "session limit" not in result.stdout:
            return result.stdout.strip()
        logger.warning("[Claude CLI] 실패 또는 세션 한도 도달 (code=%d). Gemini 백업 모델로 대체 시도합니다...", result.returncode)
    except Exception as e:
        logger.warning("[Claude CLI] 에러 발생 (%s). Gemini 백업 모델로 대체 시도합니다...", e)

    # Gemini 백업 호출 (urllib 직접 호출 — pydantic/SDK 의존성 없음)
    try:
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            env_path = Path(__file__).parent.parent / ".env"
            if env_path.exists():
                for line in env_path.read_text().splitlines():
                    line = line.strip()
                    if line and "=" in line:
                        k, _, v = line.partition("=")
                        if k.strip() in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                            api_key = v.strip()
                            break

        if api_key:
            gemini_url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"gemini-2.0-flash-lite:generateContent?key={api_key}"
            )
            gemini_payload = json.dumps({
                "contents": [{"parts": [{"text": f"System: {system}\n\nUser: {user}"}]}]
            }).encode()
            gemini_req = urllib.request.Request(
                gemini_url,
                data=gemini_payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(gemini_req, timeout=60) as r:
                gemini_resp = json.loads(r.read())
                text = gemini_resp["candidates"][0]["content"]["parts"][0]["text"]
                if text:
                    logger.info("[Gemini] 백업 모델 호출 성공 (urllib)")
                    return text.strip()
    except Exception as e:
        logger.warning("[Gemini 백업] 호출 실패: %s", e)

    # LM Studio 로컬 폴백 (OpenAI-compatible, 비용 0)
    try:
        lm_url = "http://127.0.0.1:1234/v1/chat/completions"
        lm_payload = {
            "model": "google/gemma-4-12b",
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user}
            ],
            "max_tokens": 2048,
            "temperature": 0.7
        }
        lm_body = json.dumps(lm_payload).encode()
        lm_req = urllib.request.Request(
            lm_url,
            data=lm_body,
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(lm_req, timeout=300) as r:
            lm_resp = json.loads(r.read())
            text = lm_resp["choices"][0]["message"]["content"]
            if text:
                logger.info("[LM Studio] 로컬 모델 호출 성공 (google/gemma-4-12b)")
                return text.strip()
    except Exception as e:
        logger.warning("[LM Studio] 호출 실패: %s", e)

    raise RuntimeError("Claude CLI, Gemini 백업, LM Studio 로컬 모델 모두 실패했습니다.")


# ── Codebase snapshot ─────────────────────────────────────────────────────────

_CORE_FILES = [
    "core/agents/base.py",
    "core/agents/result.py",
    "core/agents/evaluator.py",
    "core/harness.py",
    "core/reviewer.py",
    "core/skill_manager.py",
    "core/utils/timeout.py",
    "jobs/improvement/daily_improve.py",
]

def snapshot_codebase() -> str:
    result = subprocess.run(
        ["find", ".", "-name", "*.py", "-o", "-name", "*.md",
         "-o", "-name", "*.yaml", "-o", "-name", "*.sh"],
        capture_output=True, text=True, cwd=str(REPO_DIR)
    )
    files = sorted(f for f in result.stdout.splitlines()
                   if not any(x in f for x in [".git", "__pycache__", "venv", "node_modules"]))

    log = subprocess.run(["git", "log", "--oneline", "-10"],
                         capture_output=True, text=True, cwd=str(REPO_DIR)).stdout

    today = datetime.now().strftime("%Y-%m-%d")
    journal_path = REPO_DIR / "docs" / "journal" / f"{today}.md"
    journal = journal_path.read_text()[:2000] if journal_path.exists() else ""

    agents_md = REPO_DIR / "AGENTS.md"
    agents = agents_md.read_text()[:1500] if agents_md.exists() else ""

    conventions_dir = REPO_DIR / "docs" / "conventions"
    conventions = []
    if conventions_dir.exists():
        for path in sorted(conventions_dir.glob("*.md")):
            conventions.append(f"### {path.name}\n{path.read_text()[:1200]}")

    # Include contents of core files for richer LLM context
    core_snippets = []
    for rel in _CORE_FILES:
        path = REPO_DIR / rel
        if path.exists():
            content = path.read_text(encoding="utf-8")[:2000]
            core_snippets.append(f"### {rel}\n```python\n{content}\n```")

    return "\n".join([
        "## 파일 목록\n" + "\n".join(files),
        f"\n## 최근 커밋\n{log}",
        f"\n## 핵심 파일 내용\n" + "\n\n".join(core_snippets) if core_snippets else "",
        f"\n## 오늘 일지\n{journal}" if journal else "",
        f"\n## AGENTS.md\n{agents}" if agents else "",
        f"\n## Conventions\n" + "\n\n".join(conventions) if conventions else "",
    ])


# ── Analysis & Implementation ─────────────────────────────────────────────────

def _parse_json_items(response: str) -> list[dict]:
    start, end = response.find("["), response.rfind("]") + 1
    if start == -1 or end == 0:
        return []
    try:
        items = json.loads(response[start:end])
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return items
    except json.JSONDecodeError:
        pass
    return []


def analyze_improvements(snapshot: str) -> list[dict]:
    system = (
        "You are a senior software architect reviewing SODA-agent (Python agent framework). "
        "Suggest 5 concrete, small improvements. Each must be implementable in under 50 lines. "
        "IMPORTANT: Your ENTIRE response must be ONLY a raw JSON array. "
        "No explanation, no markdown fences, no prose before or after. "
        "Start your response with [ and end with ]. "
        'Example: [{"id":1,"title":"...","file":"path/to/file.py","description":"what to change","difficulty":"easy|medium"}]'
    )
    user_prompt = f"SODA-agent codebase:\n\n{snapshot}"

    for attempt in range(3):
        response = call_claude(system, user_prompt)
        items = _parse_json_items(response)
        if items:
            return items
        logger.warning("JSON 파싱 실패 (시도 %d/3), 재시도...", attempt + 1)

    return []


def implement_improvement(item: dict, snapshot: str) -> bool:
    target = REPO_DIR / item["file"]
    existing = f"\nExisting:\n```\n{target.read_text()[:3000]}\n```" if target.exists() else ""

    system = "Output ONLY the complete new file content. No explanation, no markdown fences."
    prompt = (f"Implement: {item['title']}\nFile: {item['file']}\n"
              f"Description: {item['description']}{existing}\n\nContext:\n{snapshot[:2000]}")

    content = call_claude(system, prompt)
    if content.startswith("```"):
        lines = content.splitlines()
        content = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:])

    try:
        if target.suffix == ".py":
            compile(content, str(target), "exec")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return True
    except SyntaxError as e:
        logger.error("Python 문법 검증 실패: %s: %s", target, e)
        return False
    except Exception as e:
        logger.error("파일 쓰기 실패: %s", e)
        return False


def git_commit_push(title: str, file_path: str) -> bool:
    try:
        subprocess.run(["git", "add", file_path], cwd=str(REPO_DIR), check=True)
        subprocess.run(
            ["git", "commit", "-m",
             f"improve: {title}\n\nCo-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>"],
            cwd=str(REPO_DIR), check=True
        )
        subprocess.run(["git", "push", "origin", "main"], cwd=str(REPO_DIR), check=True)
        return True
    except subprocess.CalledProcessError:
        return False


def write_journal(items: list[dict], chosen: dict, success: bool):
    sys.path.insert(0, str(REPO_DIR))
    from core.journal import Journal
    j = Journal(REPO_DIR)
    j.write_note(
        "일일 개선 분석 — " + ", ".join(f"[{i['difficulty']}] {i['title']}" for i in items),
        tag="🔍"
    )
    if chosen:
        j.write_lesson(
            title=chosen["title"],
            context=f"자동 개선 루틴 — {chosen['file']}",
            lesson=chosen["description"],
            action="" if success else "구현 실패 — 다음 실행 시 재시도"
        )


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    today = datetime.now().strftime("%m/%d")
    logger.info("SODA-agent 자동 개선 시작")

    # 1. 스냅샷
    logger.info("📊 코드베이스 분석 중...")
    snapshot = snapshot_codebase()

    # 2. 개선 항목 도출
    logger.info("🤔 개선 항목 분석 중...")
    try:
        items = analyze_improvements(snapshot)
    except Exception as e:
        send_telegram(f"⚠️ *SODA-agent 개선 분석 실패* ({today})\n`{str(e)[:200]}`")
        return

    if not items:
        send_telegram(f"⚠️ SODA-agent 개선 항목을 파싱하지 못했습니다 ({today})")
        return

    # 3. 후보 목록 인라인 버튼으로 전송
    items_text = "\n".join(
        f"  {i+1}. `[{it['difficulty']}]` {it['title']}" for i, it in enumerate(items)
    )
    send_with_buttons(
        f"🤖 *SODA-agent 일일 개선* ({today})\n\n"
        f"*개선 후보 목록:*\n{items_text}\n\n"
        f"아래 버튼을 탭하면 해당 항목을 구현합니다.\n"
        f"_{WAIT_MINUTES}분 내 선택 없으면 1번 자동 실행_",
        items
    )

    # 4. 버튼 탭 대기 (callback_query — openclaw와 충돌 없음)
    reply = wait_for_button(timeout_sec=WAIT_MINUTES * 60)

    if reply and reply.isdigit():
        idx = int(reply) - 1
        if 0 <= idx < len(items):
            chosen = items[idx]
            send_telegram(f"✅ *{idx+1}번 선택*\n`{chosen['title']}`\n\n구현 시작합니다...")
        else:
            chosen = items[0]
            send_telegram(f"⚠️ 범위 초과. 1번으로 진행합니다.")
    else:
        logger.info("선택 없음 — 자동으로 easy 1번 선택")
        easy = [i for i in items if i.get("difficulty") == "easy"]
        chosen = easy[0] if easy else items[0]
        send_telegram(f"⏰ *시간 초과 — 자동 실행*\n`{chosen['title']}`")

    # 5. 구현 & Gemma 코드리뷰 재귀적 개선 루프 (Ralph-Loop)
    logger.info("⚙️ 구현 중 (Gemma 자동 코드리뷰 루프 포함): %s", chosen['title'])
    sys.path.insert(0, str(REPO_DIR))
    try:
        from core.reviewer import GemmaReviewer
        reviewer = GemmaReviewer(REPO_DIR)
        success = reviewer.recursive_improve(chosen, snapshot, implement_improvement)
    except Exception as e:
        logger.warning("⚠️ [Ralph-Loop] 로더 오류 (%s). 기본 단일 구현으로 진행합니다.", e)
        success = implement_improvement(chosen, snapshot)

    # 6. 커밋/푸시
    pushed = git_commit_push(chosen["title"], chosen["file"]) if success else False

    # 7. 일지
    write_journal(items, chosen, success and pushed)

    # 8. 완료 알림
    status = "✅ 완료" if (success and pushed) else "⚠️ 실패"
    send_telegram(
        f"🏁 *구현 {status}* ({today})\n\n"
        f"*항목:* `{chosen['title']}`\n"
        f"*파일:* `{chosen['file']}`\n"
        f"*상태:* {status}" +
        ("\n\ngit push 완료 ✓" if pushed else "")
    )
    logger.info("완료: %s — %s", chosen['title'], status)


if __name__ == "__main__":
    main()
