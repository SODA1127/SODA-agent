#!/usr/bin/env python3
"""
SODA-agent 자동 일일 개선 스크립트

두 단계로 나뉜다. **분석은 자동, 구현은 승인받고.**

  제안 (크론, 매일 09:05)   python3 daily_improve.py
      코드베이스 분석 → 후보 5개를 jobs/improvement/pending.json 에 저장하고
      텔레그램으로 목록만 보낸다. **여기서 끝. 코드는 손대지 않는다.**

  구현 (사람이 고른 뒤)      python3 daily_improve.py --implement N
      pending.json 의 N 번 항목을 구현 → Qwen 리뷰 → 커밋 → 푸시.

⚠️ 왜 쪼갰나 (2026-09-14)
   예전엔 한 번에 분석하고 곧바로 구현·푸시까지 갔다. 선택 대기는
   `SODA_WAIT_MINUTES=0` 이라 **0초**였고, 버튼은 봇 토큰을 openclaw 와 공유해
   409 로 애초에 동작하지 않았다(아래 wait_for_button 주석 참고). 결국 지미는
   후보 목록을 받자마자 이미 구현·푸시가 끝나 있는 걸 보게 됐다.

   그날 자동으로 고른 항목이 `Optimize estimate_tokens performance` 였는데,
   실측해 보니 호출당 1마이크로초(약 2%) 빨라지는 무의미한 변경이었고,
   덤으로 상관없는 함수의 독스트링을 `context windowwindow` 로 망가뜨린 채
   origin/main 까지 푸시됐다. 검토 없는 자동 푸시는 이득보다 손해가 크다.

   버튼을 되살리려면 SODA 전용 봇 토큰이 필요한데(토큰 공유가 409 의 원인),
   그건 사람이 BotFather 로 만들어야 한다. 그래서 폴링을 아예 버리고
   **보내기 전용**으로 바꿨다 — sendMessage 는 충돌하지 않는다.

   옛 동작(분석 즉시 자동 구현)이 필요하면 SODA_AUTO_IMPLEMENT=1.
"""
from __future__ import annotations

# ⚠️ 예전에 여기 이 두 줄이 있었다 (2026-09-14 제거):
#
#     import ssl
#     ssl._create_default_https_context = ssl._create_unverified_context
#
#   **프로세스 전체의 TLS 인증서 검증을 껐다.** 이 스크립트는 텔레그램 봇
#   토큰과 Gemini API 키를 실어 HTTPS 를 타므로, 중간자가 인증서를 위조해도
#   그대로 넘겨주는 상태였다. 그것도 이 모듈을 import 하는 모든 코드에 걸린다.
#
#   붙은 이유는 아마 로컬 인증서 문제였을 텐데, 지금은 certifi 로 잘 검증된다
#   (api.telegram.org · generativelanguage.googleapis.com 실측 확인).
#   다시 인증서 오류가 나면 검증을 끄지 말고 certifi 를 갱신할 것:
#       python3 -m pip install --upgrade certifi

import fcntl
import logging
import os
import ssl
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
WAIT_MINUTES = int(os.environ.get("SODA_WAIT_MINUTES", "30"))  # 사용자 답장 대기 시간 (환경변수로 오버라이드 가능)

# 제안 단계가 남기고 구현 단계가 읽는 후보 목록.
PENDING_PATH = Path(__file__).parent / "pending.json"

# 구현 실행을 직렬화하는 락 파일. 같은 워크트리를 두 프로세스가 동시에 재작성·
# 롤백·커밋하면 서로의 변경을 지우거나 뒤섞는다.
IMPLEMENT_LOCK_PATH = Path(__file__).parent / ".implement.lock"

# 다른 구현이 이미 돌고 있을 때의 종료 코드. 1(실패)·2(사용법 오류)와 구분한다.
EXIT_BUSY = 3

# 1 이면 옛 동작으로 돌아간다 — 분석 직후 승인 없이 구현·푸시.
AUTO_IMPLEMENT = os.environ.get("SODA_AUTO_IMPLEMENT", "0").strip() in ("1", "true", "yes")

# 1 이면 리뷰어 **모듈을 import 할 수 없을 때에 한해** 리뷰 없는 단일 구현으로
# 내려간다. 기본은 0 — 리뷰 없이는 커밋하지 않는다. recursive_improve 가 실행 중
# 예외를 내는 경우에는 이 플래그와 무관하게 절대 폴백하지 않는다.
ALLOW_UNREVIEWED_FALLBACK = os.environ.get(
    "SODA_ALLOW_UNREVIEWED_FALLBACK", "0"
).strip().lower() in ("1", "true", "yes")

# 이미 적용했거나 사람이 반려한 항목의 원장(ledger). 분석 프롬프트에 그대로 실린다.
LEDGER_PATH = Path(__file__).parent / "applied.json"

# ── 역할별 모델 (2026-11-03) ──────────────────────────────────────────────────
#
# 분석과 코딩을 **다른 모델**에 맡긴다. 둘 다 Claude Code 구독 OAuth 를 쓰는
# `claude` CLI 경로다 (ANTHROPIC_API_KEY 를 지워서 종량 과금을 막는다).
#
#   분석(ANALYSIS) = Opus 5.5
#     "뭘 고칠 값어치가 있나" 는 판단 문제다. 여기서 틀리면 뒤 공정 전체가
#     헛수고가 된다 — 실제로 27B 로컬 모델은 이미 고쳐진 타임아웃을 16번
#     다시 제안했다. 가장 좋은 모델을 여기 쓴다.
#
#   코딩(CODING) = Sonnet 5.5
#     파일 통째 재작성이라 출력 토큰이 크고, 센서·리뷰·AST 검증이 뒤를
#     받친다. 품질 대비 속도/비용이 맞는 자리다.
ANALYSIS_MODEL = os.environ.get("SODA_ANALYSIS_MODEL", "claude-opus-5-5").strip()
CODING_MODEL   = os.environ.get("SODA_CODING_MODEL", "claude-sonnet-5-5").strip()

# 로그 표시용. 실제 리뷰 모델은 core/reviewer.py 의 REVIEW_MODEL 이 정한다.
REVIEW_MODEL_LABEL = (
    os.environ.get("SODA_REVIEW_MODEL", "claude-opus-5-5").strip()
    if os.environ.get("SODA_REVIEW_BACKEND", "claude").strip().lower() == "claude"
    else "qwen38-local"
)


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


# ── TLS ──────────────────────────────────────────────────────────────────────

def _ssl_context() -> ssl.SSLContext:
    """인증서를 검증하는 컨텍스트. CA 번들을 환경에 맡기지 않는다.

    ⚠️ 왜 명시하나 (2026-09-15)
       전역 검증 우회(`_create_default_https_context = _create_unverified_context`)를
       걷어낸 뒤, 크론 실행에서 self-signed 인증서 오류가 보고됐다. 파이썬이
       어떤 CA 번들을 잡는지는 **인터프리터와 설치 방식에 따라 달라서**, 내
       셸에서 되는 게 크론에서 된다는 보장이 없다. certifi 가 있으면 그걸
       못 박아 환경 차이를 없앤다.

       ⚠️ 검증을 끄는 방향으로는 절대 되돌리지 말 것. 이 스크립트는 텔레그램
          봇 토큰과 Gemini API 키를 실어 보낸다. 인증서 오류가 나면
          `python3 -m pip install --upgrade certifi` 가 답이다.
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        logger.warning("certifi 가 없다 — 시스템 기본 CA 번들로 검증한다.")
        return ssl.create_default_context()


_SSL_CTX = _ssl_context()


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
        with urllib.request.urlopen(req, timeout=15, context=_SSL_CTX) as r:
            return json.loads(r.read())
    except Exception as e:
        logger.warning("[Telegram/%s] 실패: %s", method, e)
        return {}

def send_telegram(text: str, markdown: bool = True):
    """텔레그램으로 보낸다.

    ⚠️ `markdown=False` 를 쓸 자리가 따로 있다. 모델이 만든 문장을 그대로 실어
       보낼 때다. 2026-09-14 에 후보 목록을 Markdown 으로 보내다 400 Bad Request
       로 통째로 날아갔다 — 항목 이름에 `Skill._load_skill_md` 처럼 밑줄이 들어
       있으면 텔레그램이 italic 시작으로 읽고 짝이 안 맞아 파싱이 깨진다.
       **본문을 우리가 안 만든 메시지는 서식을 포기하고 확실히 배달한다.**
       그리고 Markdown(v1) 에는 `**bold**` 가 없다. `*bold*` 다.
    """
    if not TELEGRAM_BOT_TOKEN:
        logger.warning("[Telegram] 토큰 없음")
        return
    params = {"chat_id": TELEGRAM_CHAT_ID, "text": text}
    if markdown:
        params["parse_mode"] = "Markdown"
    result = _tg("sendMessage", **params)
    if result.get("ok"):
        logger.info("[Telegram] 전송 완료")
        return
    if markdown:
        # 서식 때문에 거절당했을 수 있다. 평문으로 한 번 더 — 알림이 사라지는
        # 것보다 못생긴 알림이 낫다.
        logger.warning("[Telegram] Markdown 전송 실패 — 평문으로 재시도한다.")
        if _tg("sendMessage", chat_id=TELEGRAM_CHAT_ID, text=text).get("ok"):
            logger.info("[Telegram] 평문 전송 완료")

# 버튼 콜백 접두사. openclaw 가 `callback_data: <값>` 텍스트로 에이전트에게
# 넘겨주므로, 값만 보고 무슨 일을 해야 하는지 알 수 있어야 한다. 예전엔 "1" 처럼
# 번호만 보냈는데 그것만 받으면 무슨 1번인지 알 수 없다.
CALLBACK_PREFIX = "soda-implement"


def send_with_buttons(text: str, items: list[dict]) -> int:
    """후보 목록을 인라인 버튼과 함께 보낸다.

    탭하면 이 스크립트가 받는 게 아니다. 텔레그램은 **봇 토큰 하나당 getUpdates
    롱폴을 하나만** 허용하고 그건 openclaw 가 쓰고 있다(그래서 폴링하면 409).
    대신 openclaw 가 플러그인이 claim 하지 않은 콜백을 에이전트에게
    `callback_data: <값>` 텍스트로 넘긴다 — 클로봇이 그걸 보고
    `--implement N` 을 돌린다. 그래서 이 함수는 **보내고 끝낸다.**

    ⚠️ parse_mode 를 쓰지 않는다. 항목 제목에 `_carry_out` 처럼 밑줄이 들어가면
       Markdown 파서가 깨져 전송 자체가 실패한다.
    """
    keyboard = [
        [{
            "text": f"{i+1}. {(ko(it, 'title') or '?')[:48]}",
            "callback_data": f"{CALLBACK_PREFIX}:{i+1}",
        }]
        for i, it in enumerate(items)
    ]
    # 전체 실행은 맨 아래 따로 둔다. 번호 버튼을 누르려다 잘못 눌리면
    # 5건이 연달아 커밋·푸시되므로, 개수를 라벨에 박아 무게를 보이게 한다.
    if len(items) > 1:
        keyboard.append([{
            "text": f"⚡ 전체 {len(items)}건 실행",
            "callback_data": f"{CALLBACK_PREFIX}:all",
        }])
    result = _tg("sendMessage", json_body={
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "reply_markup": {"inline_keyboard": keyboard},
    })
    msg = result.get("result", {})
    logger.info("[Telegram] 버튼 메시지 전송: message_id=%s", msg.get('message_id'))
    return msg.get("message_id", 0)

def answer_callback(callback_query_id: str):
    _tg("answerCallbackQuery", callback_query_id=callback_query_id)

def wait_for_button(timeout_sec: int = WAIT_MINUTES * 60) -> str | None:
    """버튼 탭을 기다린다. **SODA_WAIT_MINUTES=0 이면 텔레그램을 아예 안 건드린다.**

    ⚠️ 예전 설명은 "callback_query 만 polling 하므로 openclaw 와 충돌 없음" 이었다.
       **틀렸다.** 텔레그램은 봇 토큰 하나당 getUpdates 롱폴을 **하나만** 허용한다.
       allowed_updates 는 받을 종류를 고르는 것이지 폴링 슬롯을 나누지 않는다.
       그런데 이 스크립트와 openclaw 게이트웨이가 **같은 봇 토큰**을 쓴다
       (해시 대조로 확인, 2026-09-13). 그래서 여기서 폴링하면:

         1. 둘이 서로의 롱폴을 끊는다 (409 Conflict) — 그래서 버튼 탭이 한 번도
            안 잡히고 늘 "⏰ 시간 초과 — 자동 실행" 으로 떨어졌다.
         2. openclaw 텔레그램 채널이 재접속하며 세션 파일을 건드리는데, 크론은
            긴 bash 호출 동안 프롬프트 잠금을 놓은 상태라 그걸 탈취로 읽는다:
            EmbeddedAttemptSessionTakeoverError: session file changed while
            embedded prompt lock was released  →  크론 3연속 실패.

       즉 **openclaw 가 자기 연결을 끊는 스크립트를 자기가 실행하고 있었다.**
       버튼을 되살리려면 SODA 전용 봇 토큰을 따로 파야 한다(같은 봇이면 안 된다).
    """
    if timeout_sec <= 0:
        logger.info("[Telegram] 버튼 대기 꺼짐 (SODA_WAIT_MINUTES=0) — 1번 자동 실행")
        return None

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

def call_qwen38(system: str, user: str) -> str:
    qwen_url = "http://127.0.0.1:8008/v1/chat/completions"
    qwen_payload = {
        "model": "mtplx-qwen38-27b-optimized-speed",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user}
        ],
        "max_tokens": 4096,
        "temperature": 0.7,
        # ⚠️ 이 모델은 추론 모델이라 생성 토큰을 thinking 에 먼저 쓴다. 끄지 않으면
        #    한도만 채우고 본문이 비거나, 프롬프트가 길 때 응답이 수십 분 걸린다
        #    (2026-09-13 실행에서 한 호출이 34분). reviewer.py 와 같은 설정이다.
        "reasoning_effort": "none",
        "chat_template_kwargs": {"enable_thinking": False},
    }
    qwen_body = json.dumps(qwen_payload).encode()
    qwen_req = urllib.request.Request(
        qwen_url,
        data=qwen_body,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(qwen_req, timeout=LLM_TIMEOUT) as r:
        qwen_resp = json.loads(r.read())
        msg = qwen_resp["choices"][0]["message"]
        # ⚠️ reasoning_content 로 폴백하지 않는다 — 사고 과정이 결과로 둔갑한다.
        text = (msg.get("content") or "").strip()
        if text:
            logger.info("[Qwen 3.8] 로컬 모델 호출 성공 (mtplx-qwen38-27b-optimized-speed)")
            return text.strip()
    raise RuntimeError("Qwen 3.8 응답이 비어 있습니다.")


class SubscriptionExhausted(RuntimeError):
    """구독 세션 한도. **모델을 바꿔도 소용없다** — 계정 단위 한도다.

    ⚠️ 2026-11-04 09:05 에 이게 없어서 한 번의 실패가 두 번의 낭비가 됐다.
       Opus 가 한도로 막혔는데 "지정 모델만 막힌 경우" 와 구분이 안 돼서
       기본 모델로 한 번 더 호출했고, 같은 구독이니 당연히 또 막혔다.
    """


def call_claude_cli(system: str, user: str, model: str | None) -> str:
    """구독 OAuth 로 `claude` CLI 를 한 번 호출한다. 실패하면 raise.

    ⚠️ env 에서 ANTHROPIC_API_KEY 를 **지운다.** 남아 있으면 CLI 가 종량 과금
       API 키로 붙어서, 구독 한도로 돌리려던 호출이 청구서가 된다.

    ⚠️ timeout 은 LLM_TIMEOUT(기본 420초)을 쓴다. 예전엔 120초 고정이었는데,
       스냅샷을 자르지 않고 통째로 주기 시작하면서 입력이 커졌다 — Opus 가
       90KB 를 읽고 판단하는 데 120초는 모자란다.
    """
    claude_env = os.environ.copy()
    claude_env.pop("ANTHROPIC_API_KEY", None)

    cmd = ["claude", "-p", f"{system}\n\n{user}", "--output-format", "text"]
    if model:
        cmd += ["--model", model]

    # stdin=DEVNULL 로 "Warning: no stdin data..." 경고와 3초 대기를 피한다.
    result = subprocess.run(
        cmd, capture_output=True, text=True,
        timeout=LLM_TIMEOUT, stdin=subprocess.DEVNULL, env=claude_env,
    )
    # ⚠️ 한도 마커는 **실패했을 때 stderr 에서만** 찾는다.
    #    예전엔 stdout+stderr 를 합쳐서 returncode 와 무관하게 봤다. 그런데 이
    #    문장 자체가 daily_improve.py / reviewer.py 에 문자열 리터럴로 들어 있어서,
    #    코딩 단계가 두 파일 중 하나를 통째로 다시 써서 **성공적으로** 돌려주면
    #    그 응답 안에 마커가 들어 있다 — 멀쩡한 Sonnet 결과가 SubscriptionExhausted
    #    로 분류돼 버려지고, 기본 모델 재시도도 건너뛰고 Gemini/Qwen 으로 떨어졌다.
    #    (피하려고 만든 12B 품질 폴백으로 정확히 떨어지는 셈이다.)
    if result.returncode != 0:
        stderr_text = (result.stderr or "").strip()
        if "session limit" in stderr_text:
            raise SubscriptionExhausted(f"구독 세션 한도 도달 (model={model or 'default'})")
        raise RuntimeError(
            f"claude CLI 실패 (code={result.returncode}, model={model or 'default'}): "
            f"{stderr_text[:300]}"
        )
    text = (result.stdout or "").strip()
    if not text:
        raise RuntimeError(f"claude CLI 응답이 비어 있다 (model={model or 'default'})")
    logger.info("[Claude CLI] 호출 성공 (model=%s)", model or "default")
    return text


def call_claude(system: str, user: str, model: str | None = None) -> str:
    """역할에 맞는 모델로 호출한다. `model` 을 안 주면 분석 모델을 쓴다.

    ⚠️ 2026-11-03 이전까지 기본 경로는 **로컬 Qwen 3.8 강제**였다
       (`jobs/.env` 의 SODA_FORCE_MODEL=local). 구독 한도를 아끼려는 설정이었지만
       대가가 컸다 — 27B 모델이 이미 고쳐진 항목을 반복 제안하고, :8008 서버가
       꺼지면 루틴이 8일을 조용히 공회전했다. 이제 기본은 구독 OAuth 고,
       로컬은 SODA_FORCE_MODEL 을 **명시해야만** 쓴다.
    """
    force_model = os.environ.get("SODA_FORCE_MODEL", "").lower()
    if force_model in ("qwen", "qwen38", "qwen3.8", "3.8", "local"):
        logger.info("[Model] SODA_FORCE_MODEL=%s 설정됨 -> Qwen 3.8 우선 호출", force_model)
        try:
            return call_qwen38(system, user)
        except Exception as e:
            # ⚠️ 예전엔 여기서 **일반 체인으로 내려갔다.** 즉 SODA_FORCE_MODEL=local
            #    을 걸어 둬도 로컬이 한 번 실패하면 Claude CLI → Gemini(유료 키)로
            #    조용히 넘어갔다. 요금을 끊으려고 건 설정이 요금을 내는 길이 된다.
            #    강제는 강제다 — 실패하면 실패로 끝낸다.
            logger.error("[Qwen 3.8 강제 호출 실패] %s — 유료 경로로 넘어가지 않는다.", e)
            raise

    wanted = model or ANALYSIS_MODEL
    exhausted = False
    try:
        return call_claude_cli(system, user, wanted)
    except SubscriptionExhausted as e:
        # 계정 한도다. 다른 모델로 재시도하는 건 순수한 낭비다 — 건너뛴다.
        logger.warning("[Claude CLI] %s: %s — 모델 교체 재시도 생략", wanted, e)
        exhausted = True
    except subprocess.TimeoutExpired as e:
        # ⚠️ 타임아웃은 "이 모델명을 쓸 수 없다" 가 아니라 "이 프롬프트가 느리다" 다.
        #    기본 모델로 같은 프롬프트를 다시 보내면 LLM_TIMEOUT 만큼을 또 태운다.
        #    기본 모델 재시도는 건너뛰고 Gemini/Qwen 폴백으로 바로 간다.
        logger.warning(
            "[Claude CLI] %s 타임아웃 (%s초) — 기본 모델 재시도 생략: %s",
            wanted, e.timeout, e,
        )
        exhausted = True
    except Exception as e:
        logger.warning("[Claude CLI] %s 실패: %s", wanted, e)

    # 지정 모델만 막힌 경우(모델명 변경·접근 불가)를 구독 전체 장애와 구분한다.
    if not exhausted:
        try:
            return call_claude_cli(system, user, None)
        except Exception as e:
            logger.warning("[Claude CLI] 기본 모델도 실패 (%s). Gemini 백업 시도...", e)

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
            with urllib.request.urlopen(gemini_req, timeout=60, context=_SSL_CTX) as r:
                gemini_resp = json.loads(r.read())
                text = gemini_resp["candidates"][0]["content"]["parts"][0]["text"]
                if text:
                    logger.info("[Gemini] 백업 모델 호출 성공 (urllib)")
                    return text.strip()
    except Exception as e:
        logger.warning("[Gemini 백업] 호출 실패: %s", e)

    # 3순위(마지막): Qwen 3.8 로컬 폴백 (MTPLX, 포트 8008, 비용 0, 고정확도)
    #
    # ⚠️ 예전엔 여기 뒤에 LM Studio(포트 1234, google/gemma-4-12b) 4순위가 더 있었다.
    #    뺐다 — 12B 모델이 만든 코드가 조용히 커밋되는 게 "구현 실패"보다 나쁘다.
    #    Qwen 3.8 이 못 하면 그냥 실패로 끝내고 다음 실행에 재시도한다.
    try:
        return call_qwen38(system, user)
    except Exception as e:
        logger.warning("[Qwen 3.8] 호출 실패: %s", e)

    raise RuntimeError("Claude CLI, Gemini 백업, Qwen 3.8 모두 실패했습니다.")


# ── Codebase snapshot ─────────────────────────────────────────────────────────

# 스냅샷에 실을 파일 하나당 최대 바이트.
#
# 핵심 파일 중 가장 큰 게 이 파일 자신(jobs/improvement/daily_improve.py, ~46KB)
# 이다. 전체 스냅샷은 ~115KB(약 3만 토큰)로 Opus 입력에 넉넉히 들어간다.
# 여유를 둔 이유: 한도에 턱걸이로 맞춰 두면 파일이 조금 자라는 순간 다시
# **조용히 잘리기 시작한다.** 그게 애초에 16회 중복 제안을 만든 실패 양상이다.
# 그래도 넘치는 파일이 생기면 자른 사실을 본문에 명시한다 (아래 주석 참고).
MAX_SNAPSHOT_FILE_BYTES = int(os.environ.get("SODA_SNAPSHOT_FILE_BYTES", "80000"))


# ── 처리 완료 원장 (ledger) ───────────────────────────────────────────────────
#
# 모델은 매일 백지에서 시작한다. 자기가 어제 뭘 제안했고 그게 적용됐는지
# 반려됐는지 알 방법이 없으면, 같은 결론에 영원히 다시 도달한다.
# 스냅샷 절단(위)이 1차 원인이었고, 기억 없음이 2차 원인이다. 둘 다 막는다.

def load_ledger() -> dict:
    if not LEDGER_PATH.exists():
        return {"applied": [], "rejected": []}
    try:
        data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("원장 읽기 실패 (%s) — 빈 원장으로 진행한다.", e)
        return {"applied": [], "rejected": []}
    data.setdefault("applied", [])
    data.setdefault("rejected", [])
    return data


def ledger_text() -> str:
    """분석 프롬프트에 실을 사람이 읽을 수 있는 원장 요약."""
    data = load_ledger()
    lines = []
    for entry in data.get("applied", []):
        lines.append(
            f"- [DONE {entry.get('date','?')}] {entry.get('title','?')} "
            f"({entry.get('file','?')}) — {entry.get('note','적용 완료')}"
        )
    for entry in data.get("rejected", []):
        lines.append(
            f"- [REJECTED {entry.get('date','?')}] {entry.get('title','?')} "
            f"({entry.get('file','?')}) — {entry.get('note','반려')}"
        )
    if not lines:
        return "(아직 없음)"
    return "\n".join(lines)


def ledger_record(item: dict, note: str, bucket: str = "applied") -> None:
    """적용/반려를 원장에 남긴다. 실패해도 본 작업을 막지 않는다."""
    try:
        data = load_ledger()
        data.setdefault(bucket, []).append({
            "date": datetime.now().strftime("%Y-%m-%d"),
            "title": item.get("title", "?"),
            "file": item.get("file", "?"),
            "note": note,
        })
        LEDGER_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info("원장에 기록: [%s] %s", bucket, item.get("title", "?"))
    except Exception as e:
        logger.warning("원장 기록 실패 (%s) — 무시하고 계속한다.", e)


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

    # ⚠️ 예전엔 `-10` 이었다. 이 저장소는 매일 `docs(journal): 자동 일지` 를
    #    커밋하므로 최근 10개가 **전부 일지**였다 — 즉 "무엇이 이미 고쳐졌나"
    #    라는 신호가 스냅샷에서 완전히 사라졌다. 일지 커밋을 걷어내고 본다.
    raw_log = subprocess.run(
        ["git", "log", "--oneline", "-200"],
        capture_output=True, text=True, cwd=str(REPO_DIR),
    ).stdout
    real = [ln for ln in raw_log.splitlines() if "docs(journal)" not in ln]
    log = "\n".join(real[:25]) or raw_log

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

    # 핵심 파일 본문.
    #
    # ⚠️⚠️ 예전엔 `[:2000]` 이었다. **이게 "이미 고친 걸 또 제안" 하던 진짜
    #      원인이다.** core/agents/base.py 는 12,719바이트인데 앞 2,000바이트만
    #      보여 줬다. 그 파일의 `timeout=180` 은 9,204바이트 지점에 있어서
    #      모델 눈에 한 번도 보인 적이 없다 — 그래서 `import requests` 만 보고
    #      "타임아웃이 없다" 고 결론 내리고 **16번** 같은 제안을 올렸다
    #      (2026-09-14 ~ 10-26). core/reviewer.py 의 `_feedback_fallback` 도
    #      2,248바이트 지점이라 똑같이 잘려서, 이미 있는 try/except 를
    #      "추가하라" 고 제안했다.
    #
    #      교훈: **조용히 자르면 모델은 잘린 걸 모른다.** 없는 것과
    #      안 보여 준 것을 구분할 방법이 없다. 그래서 (1) 한도를 파일이 다
    #      들어갈 만큼 올리고, (2) 그래도 넘치면 자른 사실을 본문에 써서
    #      "이 아래는 못 봤다" 고 알려 준다.
    core_snippets = []
    for rel in _CORE_FILES:
        path = REPO_DIR / rel
        if not path.exists():
            continue
        content = path.read_text(encoding="utf-8")
        note = ""
        if len(content.encode()) > MAX_SNAPSHOT_FILE_BYTES:
            content = content[:MAX_SNAPSHOT_FILE_BYTES]
            note = (
                f"\n# ⚠️ TRUNCATED at {MAX_SNAPSHOT_FILE_BYTES} bytes — "
                f"the rest of {rel} is NOT shown. Do NOT claim anything is "
                f"missing from this file based on this excerpt."
            )
        core_snippets.append(f"### {rel}\n```python\n{content}{note}\n```")

    return "\n".join([
        "## 파일 목록\n" + "\n".join(files),
        f"\n## 최근 커밋 (일지 커밋 제외)\n{log}",
        f"\n## 이미 처리된 항목 (다시 제안 금지)\n{ledger_text()}",
        f"\n## 핵심 파일 내용\n" + "\n\n".join(core_snippets) if core_snippets else "",
        f"\n## 오늘 일지\n{journal}" if journal else "",
        f"\n## AGENTS.md\n{agents}" if agents else "",
        f"\n## Conventions\n" + "\n\n".join(conventions) if conventions else "",
    ])


# ── Analysis & Implementation ─────────────────────────────────────────────────

def _parse_json_items(response: str):
    """JSON 배열을 꺼낸다.

    ⚠️ **빈 배열과 파싱 실패를 구분한다.** 둘 다 `[]` 로 돌려주면 "고칠 게 없다"
       와 "모델이 헛소리를 했다" 가 같은 신호가 되어, 재시도해야 할 때 조용히
       넘어가거나 재시도 안 해도 될 때 세 번 더 부른다.
       파싱 실패는 None, 정상적인 빈 목록은 [].
    """
    start, end = response.find("["), response.rfind("]") + 1
    if start == -1 or end == 0:
        return None
    try:
        items = json.loads(response[start:end])
    except json.JSONDecodeError:
        return None
    if not isinstance(items, list):
        return None
    if not items:
        return []
    if not all(isinstance(it, dict) and it.get("title") and it.get("file") for it in items):
        return None
    return items


# 값어치 순서. 자동 모드가 items[0] 을 집으므로 정렬 순서가 곧 우선순위다.
_IMPACT_RANK = {"high": 0, "medium": 1, "low": 2}


def ko(item: dict, field: str) -> str:
    """사람이 읽을 한국어 필드. 없으면 영어 원문으로 떨어진다.

    분석 모델이 `title_ko` / `why_ko` 를 빼먹을 수 있고, 이 기능이 생기기
    전에 만들어진 pending.json 에는 애초에 없다. **없다고 터지면 안 된다** —
    한국어 설명은 읽기 편의이고 목록 전송이 그것 때문에 실패하면 손해다.
    """
    value = item.get(f"{field}_ko")
    if isinstance(value, str) and value.strip():
        return value.strip()
    fallback = item.get(field)
    return fallback.strip() if isinstance(fallback, str) else ""


def analyze_improvements(snapshot: str) -> list[dict]:
    """정말 할 만한 개선만 고른다. 없으면 빈 목록.

    ⚠️ 예전 프롬프트는 "Suggest 5 concrete improvements" 였다. **개수를 못
       박으면 모델은 없는 것도 만들어 낸다.** 2026-09-14 에 그렇게 나온 게
       `Optimize estimate_tokens performance` 로, 실측 결과 호출당 1마이크로초
       (약 2%) 빨라지는 변경이었다. 고칠 값어치가 없으면 없다고 말할 수 있어야
       한다 — 그래서 0~5개를 허용하고 빈 배열을 정답으로 인정한다.
    """
    system = (
        "You are a senior software architect reviewing SODA-agent (Python agent framework). "
        "List ONLY improvements you would defend in a code review as worth a maintainer's time. "
        "Return between 0 and 5 of them. Fewer good items beats padding the list. "
        "If the codebase has nothing worth changing today, return an empty array [] — "
        "that is a valid and expected answer, not a failure. "
        "Each item must be implementable in under 50 lines. "
        "REJECT these: micro-optimizations with no measurable effect (e.g. swapping a "
        "generator expression for a loop), cosmetic rewording, renaming that changes nothing, "
        "and speculative abstraction for needs that do not exist yet. "
        "PREFER: real bugs, missing timeouts or error handling on I/O, resource leaks, "
        "silent failure paths, and correctness gaps. "
        # ⚠️ 아래 두 규칙이 '이미 고친 것 재제안' 재발 방지선이다. 스냅샷 절단
        #    수정만으로 대부분 사라지지만, 모델이 기억이 없다는 사실은 그대로다.
        "HARD RULE — do not re-propose finished work: the snapshot contains a section "
        "'이미 처리된 항목 (다시 제안 금지)'. Anything listed there is already applied or "
        "was deliberately rejected. Do not propose it again in any rewording. "
        "HARD RULE — verify before you claim something is missing: the snapshot now "
        "contains the FULL text of each core file. Before reporting a missing timeout, "
        "missing try/except, or missing validation, search the whole file body for it. "
        "If a file is marked TRUNCATED, treat its unseen part as unknown, not as absent. "
        # ⚠️ 한국어 필드는 **사람이 읽는 쪽 전용**이다. title/description/why 는
        #    영어로 그대로 둔다 — description 은 구현 단계 프롬프트에 그대로
        #    들어가고, 코딩 모델에는 영어가 더 안전하다. 번역을 위해 호출을 한 번
        #    더 하지 않고 같은 분석 응답에서 같이 받는다(비용 0).
        "ALSO return Korean versions of two fields for the human reader: "
        "title_ko and why_ko. Write them as natural Korean that a senior Korean "
        "developer would write — not a literal word-for-word translation. "
        "Keep code identifiers, file paths and API names in their original form "
        "(e.g. get_git_diff, core/reviewer.py, RuntimeError). "
        "why_ko must explain the concrete harm, not merely restate the title. "
        "Leave title, description and why in English. "
        "IMPORTANT: Your ENTIRE response must be ONLY a raw JSON array. "
        "No explanation, no markdown fences, no prose before or after. "
        "Start your response with [ and end with ]. "
        'Item shape: {"id":1,"title":"...","title_ko":"...",'
        '"file":"path/to/file.py",'
        '"description":"what to change","difficulty":"easy|medium",'
        '"impact":"high|medium|low","why":"the concrete harm this prevents",'
        '"why_ko":"그 피해를 한국어로"}'
    )
    user_prompt = f"SODA-agent codebase:\n\n{snapshot}"

    for attempt in range(3):
        # 판단 공정 — 가장 좋은 모델(Opus 5.5)을 쓴다.
        response = call_claude(system, user_prompt, model=ANALYSIS_MODEL)
        items = _parse_json_items(response)
        if items is not None:
            items.sort(key=lambda it: _IMPACT_RANK.get(str(it.get("impact", "")).lower(), 1))
            return items
        logger.warning("JSON 파싱 실패 (시도 %d/3), 재시도...", attempt + 1)

    # ⚠️ 여기서 [] 를 돌려주면 안 된다. 이제 빈 목록은 "고칠 게 없다" 는 뜻이라
    #    모델이 세 번 헛소리한 걸 "오늘은 깨끗하다" 로 보고하게 된다.
    raise RuntimeError("개선 항목 JSON 을 세 번 모두 파싱하지 못했다.")


# 모델에게 통째로 다시 쓰라고 할 수 있는 최대 크기. 넘으면 건너뛴다.
MAX_REWRITE_BYTES = 60_000

# 로컬 모델 한 번 호출에 허용할 시간(초). 크론의 상한이 1200초라 그보다 짧아야
# 크론이 스크립트를 통째로 끊는 대신 스크립트가 스스로 정리하고 끝낼 수 있다.
LLM_TIMEOUT = int(os.environ.get("SODA_LLM_TIMEOUT", "420"))


def _toplevel_names(source: str) -> set:
    """파일의 최상위 def/class 이름. 잘려 나간 정의를 잡는 데 쓴다."""
    import ast as _ast
    try:
        tree = _ast.parse(source)
    except SyntaxError:
        return set()
    return {
        n.name for n in tree.body
        if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef))
    }


def implement_improvement(item: dict, snapshot: str) -> bool:
    target = REPO_DIR / item["file"]

    # ⚠️ 예전엔 `target.read_text()[:3000]` 이었다. **파일의 앞 3000바이트만**
    #    보여 주면서 "완전한 파일 전체를 출력하라" 고 시켰다. 모델은 시키는 대로
    #    '완전한' 파일을 냈고 나머지는 통째로 사라졌다. core/agents/base.py 는
    #    11,188바이트라 26%만 보고 다시 쓴 결과 메서드 8개(_execute_claude ·
    #    _execute_gemini · _execute_lm_studio · with_retry · execute …)가
    #    날아갔다(2026-09-13). **잘린 파일도 문법은 멀쩡해서 문법 센서가 못 잡는다.**
    #    자르지 않고 통째로 주고, 너무 크면 아예 손대지 않는다.
    prior = target.read_text(encoding="utf-8") if target.exists() else ""
    if len(prior.encode()) > MAX_REWRITE_BYTES:
        logger.error(
            "%s 는 %d바이트라 통째 재작성 대상이 아니다 (상한 %d). 건너뛴다.",
            item["file"], len(prior.encode()), MAX_REWRITE_BYTES,
        )
        return False
    existing = f"\nExisting (THE COMPLETE FILE — reproduce ALL of it):\n```\n{prior}\n```" if prior else ""

    system = "Output ONLY the complete new file content. No explanation, no markdown fences."
    prompt = (f"Implement: {item['title']}\nFile: {item['file']}\n"
              f"Description: {item['description']}{existing}\n\nContext:\n{snapshot[:2000]}")

    # 코딩 공정 — Sonnet 5.5. 출력이 파일 통째라 토큰이 크고, 뒤에 AST 검증 +
    # 리뷰어 루프가 받친다.
    content = call_claude(system, prompt, model=CODING_MODEL)
    if content.startswith("```"):
        lines = content.splitlines()
        content = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:])
    if content and not content.endswith("\n"):
        content += "\n"

    try:
        if target.suffix == ".py":
            compile(content, str(target), "exec")
            # ⚠️ 문법 검사만으로는 부족하다. 잘려 나간 파일도 문법은 멀쩡하다.
            #    있던 최상위 def/class 가 사라졌으면 재작성이 아니라 **삭제**다.
            lost = _toplevel_names(prior) - _toplevel_names(content)
            if lost:
                logger.error(
                    "생성물이 기존 정의를 잃었다 — 거부한다: %s",
                    ", ".join(sorted(lost)),
                )
                return False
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
        # ⚠️ `-- <file_path>` 로 **그 경로만** 커밋한다. 경로 없이 `git commit` 하면
        #    인덱스 전체가 들어간다 — WIP 가 많은 저장소에서 다른 파일이 이미
        #    staged 상태면 그것까지 "improve: ..." 커밋에 딸려 푸시된다.
        subprocess.run(
            ["git", "commit", "-m",
             f"improve: {title}\n\n"
             f"Co-Authored-By: Claude ({CODING_MODEL}) <noreply@anthropic.com>",
             "--", file_path],
            cwd=str(REPO_DIR), check=True
        )
    except subprocess.CalledProcessError:
        return False

    try:
        # ⚠️ push 에 타임아웃이 없으면 네트워크/인증 프롬프트에서 영원히 멈춘다.
        subprocess.run(
            ["git", "push", "origin", "main"],
            cwd=str(REPO_DIR), check=True, timeout=120,
        )
        return True
    except subprocess.TimeoutExpired:
        logger.error(
            "git push 가 120초 안에 끝나지 않았다 — 커밋은 로컬에 있지만 "
            "푸시되지 않았다: %s", title,
        )
        return False
    except subprocess.CalledProcessError:
        return False


def write_journal(items: list[dict], chosen: dict, success: bool):
    sys.path.insert(0, str(REPO_DIR))
    from core.journal import Journal
    j = Journal(REPO_DIR)
    if items:
        summary = ", ".join(
            f"[{i.get('impact', i.get('difficulty', '?'))}] {i['title']}" for i in items
        )
    else:
        summary = "손댈 만한 개선 없음 — 변경 없이 종료"
    j.write_note("일일 개선 분석 — " + summary, tag="🔍")
    if chosen:
        j.write_lesson(
            title=chosen["title"],
            context=f"자동 개선 루틴 — {chosen['file']}",
            lesson=chosen["description"],
            action="" if success else "구현 실패 — 다음 실행 시 재시도"
        )


# ── Implement lock ────────────────────────────────────────────────────────────

# 락을 쥔 파일 객체. **프로세스가 끝날 때까지 열어 둔다.** 닫거나 GC 되면 flock 이
# 풀려서 직렬화가 조용히 사라진다. 그래서 모듈 전역에 붙잡아 둔다.
_implement_lock_file = None


def acquire_implement_lock() -> bool:
    """구현 락을 non-blocking 으로 잡는다. 잡았으면 True, 이미 누가 쥐고 있으면 False.

    ⚠️ 왜 필요한가
       `--implement` 는 같은 워크트리의 파일을 통째로 다시 쓰고, 리뷰가 반려하면
       롤백하고, 승인되면 커밋·푸시한다. 두 실행이 겹치면 한쪽의 롤백이 다른 쪽의
       재작성을 지우거나, 커밋에 서로의 변경이 뒤섞인다. 버튼을 두 번 누르거나
       크론과 수동 실행이 겹치면 실제로 일어날 수 있다.

    같은 프로세스에서 이미 잡았다면 다시 잡지 않고 True 를 돌려준다 — flock 은
    파일 기술자(open file description) 단위라서, 같은 프로세스가 새로 열어 다시
    잠그려 하면 **자기 자신과 충돌**한다.

    락이 BlockingIOError 가 아닌 이유로 실패하면(권한 등) 그대로 올려 보낸다.
    """
    global _implement_lock_file
    if _implement_lock_file is not None:
        return True

    lock_file = open(IMPLEMENT_LOCK_PATH, "a+")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        logger.error(
            "다른 구현이 이미 실행 중이다 (%s) — 워크트리를 건드리지 않고 끝낸다.",
            IMPLEMENT_LOCK_PATH,
        )
        send_telegram("another implementation is already running", markdown=False)
        return False
    except Exception:
        lock_file.close()
        raise

    _implement_lock_file = lock_file
    return True


# ── Main ──────────────────────────────────────────────────────────────────────

def _carry_out(chosen: dict, items: list[dict], snapshot: str) -> bool:
    """고른 항목 하나를 구현 → 리뷰 → 커밋/푸시 → 일지 → 알림.

    ⚠️ **리뷰 없는 커밋은 없다.** 예전엔 reviewer import 와 recursive_improve 를
       하나의 `except Exception` 으로 묶고, 어떤 예외든 `implement_improvement`
       단독 호출로 폴백한 뒤 곧장 git_commit_push 로 갔다. 그런데 call_claude 는
       모든 백엔드가 실패하면 RuntimeError 를 던지고, recursive_improve 의 finally
       가 롤백한 뒤 그 예외가 여기까지 올라온다 — 그러면 롤백된 자리에서
       **검토 없는 재작성을 다시 돌려 커밋**했다. 이제:

         - ImportError (리뷰어 모듈 자체가 없음) 만 폴백 대상이고, 그마저도
           SODA_ALLOW_UNREVIEWED_FALLBACK=1 일 때만 허용한다.
         - recursive_improve 가 던진 예외는 기록하고 success=False 로 끝낸다.
    """
    today = datetime.now().strftime("%m/%d")

    logger.info(
        "⚙️ 구현 중 (coding=%s, review=%s): %s",
        CODING_MODEL, REVIEW_MODEL_LABEL, chosen["title"],
    )
    sys.path.insert(0, str(REPO_DIR))

    success = False
    try:
        from core.reviewer import Qwen38Reviewer
    except ImportError as e:
        if ALLOW_UNREVIEWED_FALLBACK:
            logger.warning(
                "⚠️ [Ralph-Loop] 리뷰어를 불러오지 못했다 (%s). "
                "SODA_ALLOW_UNREVIEWED_FALLBACK=1 이라 리뷰 없는 단일 구현으로 진행한다.", e,
            )
            try:
                success = implement_improvement(chosen, snapshot)
            except Exception as impl_err:
                logger.error("⚠️ 단일 구현 중 예외 — 커밋하지 않는다: %s", impl_err)
                success = False
        else:
            logger.error(
                "⚠️ [Ralph-Loop] 리뷰어를 불러오지 못했다 (%s). "
                "리뷰 없이는 커밋하지 않는다 (허용하려면 SODA_ALLOW_UNREVIEWED_FALLBACK=1).", e,
            )
            success = False
    else:
        try:
            reviewer = Qwen38Reviewer(REPO_DIR)
            success = bool(reviewer.recursive_improve(chosen, snapshot, implement_improvement))
        except Exception as e:
            # recursive_improve 의 finally 가 이미 롤백했다. 여기서 다시 구현하지
            # 않는다 — 검토 없는 변경이 커밋되는 경로가 된다.
            logger.error("⚠️ [Ralph-Loop] 리뷰 루프 예외 (%s) — 커밋하지 않는다.", e)
            success = False

    pushed = git_commit_push(chosen["title"], chosen["file"]) if success else False
    write_journal(items, chosen, success and pushed)

    # 원장에 남긴다. 이게 없으면 내일 분석이 같은 항목을 또 올린다.
    #
    # ⚠️ **성공만 기록한다.** 구현 실패는 "하지 말라" 가 아니라 "아직 못 했다"
    #    다. 실패를 rejected 로 넣으면 재시도해야 할 항목이 영구히 묻힌다.
    #    사람이 판단해 내리는 반려는 --reject 로 따로 넣는다.
    if success and pushed:
        ledger_record(chosen, f"{CODING_MODEL} 구현 → 리뷰 통과 → push 완료")

    status = "✅ 완료" if (success and pushed) else "⚠️ 실패"
    send_telegram(
        f"🏁 구현 {status} ({today})\n\n"
        f"항목: {ko(chosen, 'title')}\n"
        f"파일: {chosen['file']}\n"
        f"상태: {status}" +
        ("\n\ngit push 완료 ✓" if pushed else ""),
        markdown=False,
    )
    logger.info("완료: %s — %s", chosen["title"], status)
    return success and pushed


def run_proposal() -> int:
    """분석만 하고 후보를 남긴다. 코드는 건드리지 않는다."""
    today = datetime.now().strftime("%m/%d")
    logger.info("SODA-agent 개선 후보 분석 시작")

    logger.info("📊 코드베이스 분석 중...")
    snapshot = snapshot_codebase()

    logger.info("🤔 개선 항목 분석 중...")
    try:
        items = analyze_improvements(snapshot)
    except Exception as e:
        send_telegram(f"⚠️ SODA-agent 개선 분석 실패 ({today})\n{str(e)[:200]}", markdown=False)
        return 1

    if not items:
        # ⚠️ 실패가 아니다. 고칠 값어치가 있는 게 안 보인다는 **판정**이다.
        #    이걸 경고로 쏘면 "매일 뭐라도 고쳐야 한다" 는 압박이 되살아난다.
        logger.info("오늘은 손댈 만한 개선이 안 보인다 — 아무것도 하지 않는다.")
        PENDING_PATH.unlink(missing_ok=True)
        try:
            write_journal([], {}, False)
        except Exception as e:
            logger.warning("일지 기록 실패: %s", e)
        send_telegram(
            f"🧹 SODA-agent 개선 후보 ({today})\n\n"
            f"오늘은 손댈 만한 게 없어 보입니다.\n"
            f"자잘한 거야 늘 있지만, 유지보수 시간을 쓸 값어치가 있는 항목은 못 찾았습니다.\n\n"
            f"변경 없음.",
            markdown=False,
        )
        return 0

    PENDING_PATH.write_text(
        json.dumps(
            {"date": datetime.now().strftime("%Y-%m-%d"), "items": items},
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    logger.info("후보 %d개를 %s 에 저장했다.", len(items), PENDING_PATH)

    # 분석 자체도 기록해 둔다. 아무것도 안 골라도 무엇이 보였는지는 남는다.
    try:
        write_journal(items, {}, False)
    except Exception as e:
        logger.warning("일지 기록 실패: %s", e)

    if AUTO_IMPLEMENT:
        logger.warning("SODA_AUTO_IMPLEMENT=1 — 승인 없이 자동 구현으로 진행한다.")
        # 워크트리를 건드리기 전에 락부터. 다른 구현이 돌고 있으면 후보 목록만
        # 남기고 물러난다.
        if not acquire_implement_lock():
            return EXIT_BUSY
        easy = [i for i in items if i.get("difficulty") == "easy"]
        chosen = easy[0] if easy else items[0]
        send_telegram(f"⏰ 자동 실행 모드\n{chosen['title']}", markdown=False)
        return 0 if _carry_out(chosen, items, snapshot) else 1

    # 한 항목에 영어 제목 → 한국어 제목 → 파일 → 한국어 '왜' 순서로 싣는다.
    # 한국어가 영어와 똑같이 떨어진 경우(=모델이 _ko 를 안 줬다)엔 중복으로
    # 두 번 찍지 않는다.
    def _block(i: int, it: dict) -> str:
        title_en = (it.get("title") or "?").strip()
        title_ko = ko(it, "title")
        why_ko = ko(it, "why")
        lines = [f"{i+1}. [{it.get('impact','?')}/{it.get('difficulty','?')}] {title_en}"]
        if title_ko and title_ko != title_en:
            lines.append(f"   → {title_ko}")
        lines.append(f"   {it.get('file','?')}")
        if why_ko:
            lines.append(f"   왜: {why_ko}")
        return "\n".join(lines)

    items_text = "\n\n".join(_block(i, it) for i, it in enumerate(items))
    # ⚠️ 보내기만 한다. getUpdates 폴링은 openclaw 와 봇 토큰이 같아 409 가 난다.
    #    버튼 탭은 openclaw 가 받아 `callback_data: soda-implement:N` 으로
    #    클로봇에게 넘기고, 클로봇이 `--implement N` 을 돌린다.
    body = (
        f"🤖 SODA-agent 개선 후보 ({today})\n\n{items_text}\n\n"
        f"아직 아무것도 바꾸지 않았습니다.\n"
        f"아래 버튼을 누르거나, 번호를 클로봇에게 말해주세요."
    )
    try:
        send_with_buttons(body, items)
    except Exception as e:
        # 버튼이 안 되더라도 목록은 가야 한다. 읽을 수 없으면 고를 수도 없다.
        logger.warning("버튼 전송 실패 (%s) — 평문으로 보낸다.", e)
        send_telegram(body, markdown=False)
    logger.info("후보 전송 완료 — 승인 대기. 코드는 변경하지 않았다.")
    return 0


def run_implement(number: int) -> int:
    """pending.json 의 N 번 항목을 구현한다."""
    if not PENDING_PATH.exists():
        logger.error("%s 가 없다. 먼저 분석을 돌려라.", PENDING_PATH)
        return 1

    data = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    items = data.get("items", [])
    if not 1 <= number <= len(items):
        logger.error("%d 번은 범위 밖이다 (후보 %d개).", number, len(items))
        return 1

    chosen = items[number - 1]
    logger.info("%d번 선택: %s (%s)", number, chosen["title"], data.get("date", "?"))
    send_telegram(f"✅ {number}번 선택\n{ko(chosen, 'title')}\n\n구현 시작합니다...", markdown=False)

    # ⚠️ 스냅샷은 저장해 둔 걸 쓰지 않고 **지금 다시 뜬다.** 제안과 구현 사이에
    #    코드가 바뀌었을 수 있고, 낡은 스냅샷으로 통째 재작성하면 그 사이 변경이
    #    조용히 지워진다.
    return 0 if _carry_out(chosen, items, snapshot_codebase()) else 1


def run_implement_all() -> int:
    """pending.json 의 모든 항목을 위에서부터 순서대로 구현한다.

    ⚠️ 항목마다 **스냅샷을 새로 뜬다.** 같은 파일을 건드리는 항목이 둘 이상일 때
       (오늘 1번과 5번이 모두 daily_improve.py) 낡은 스냅샷으로 통째 재작성하면
       앞 항목의 변경이 조용히 지워진다. 새로 뜨면 앞 변경이 이미 반영된 파일을
       읽으므로 보존된다.

    ⚠️ 한 항목이 실패해도 **멈추지 않는다.** 항목들은 서로 독립이고, 하나가
       리뷰에서 반려됐다고 나머지를 버릴 이유가 없다. 실패한 항목은 롤백되고
       (reviewer 의 finally) 원장에도 안 들어가므로 다음 분석에서 다시 올라온다.

    항목당 구현+리뷰로 LLM 호출이 2회씩 나가고 승인되면 그때마다 push 된다.
    5건이면 호출 10회, 푸시 최대 5회다.
    """
    if not PENDING_PATH.exists():
        logger.error("%s 가 없다. 먼저 분석을 돌려라.", PENDING_PATH)
        return 1

    data = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    items = data.get("items", [])
    if not items:
        logger.error("후보가 비어 있다.")
        return 1

    total = len(items)
    logger.info("전체 실행: %d건 (%s)", total, data.get("date", "?"))
    send_telegram(
        f"🚀 전체 {total}건 구현 시작\n\n"
        + "\n".join(f"{i+1}. {ko(it, 'title')}" for i, it in enumerate(items))
        + "\n\n항목마다 구현 → 리뷰 → 승인되면 push 합니다.\n"
          "하나가 실패해도 나머지는 계속합니다.",
        markdown=False,
    )

    results = []
    for idx, item in enumerate(items, 1):
        logger.info("[%d/%d] %s", idx, total, item.get("title", "?"))
        try:
            # 매 항목마다 새 스냅샷 — 직전 항목이 같은 파일을 바꿨을 수 있다.
            ok = _carry_out(item, items, snapshot_codebase())
        except Exception as e:
            # ⚠️ 여기서 터지면 남은 항목이 전부 날아간다. 한 건의 사고가
            #    나머지를 막지 않게 잡아서 기록만 하고 계속 간다.
            logger.error("[%d/%d] 예외로 중단됨: %s", idx, total, e)
            ok = False
        results.append((idx, item, ok))

    done = [r for r in results if r[2]]
    failed = [r for r in results if not r[2]]

    lines = [f"🏁 전체 실행 끝 — 성공 {len(done)} / 실패 {len(failed)} (총 {total})", ""]
    for idx, item, ok in results:
        lines.append(f"{'✅' if ok else '⚠️'} {idx}. {ko(item, 'title')}")
    if failed:
        lines += [
            "",
            "실패한 항목은 저장소에 남지 않았습니다(롤백).",
            "원장에도 안 들어가니 다음 분석에서 다시 올라옵니다.",
        ]
    send_telegram("\n".join(lines), markdown=False)
    logger.info("전체 실행 완료: 성공 %d, 실패 %d", len(done), len(failed))

    # 하나라도 실패하면 0 이 아니다 — 스케줄러·셸이 종료코드로 알아챌 수 있게.
    return 0 if not failed else 1


def run_reject(number: int, note: str) -> int:
    """pending.json 의 N 번 항목을 '다시 제안하지 말 것' 으로 원장에 박는다.

    사람이 "이건 값어치 없다" 고 판단한 걸 기록할 곳이 없으면, 다음 분석이
    같은 항목을 또 올리고 지미가 또 거절하는 루프가 돈다.
    """
    if not PENDING_PATH.exists():
        logger.error("%s 가 없다. 먼저 분석을 돌려라.", PENDING_PATH)
        return 1
    data = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    items = data.get("items", [])
    if not 1 <= number <= len(items):
        logger.error("%d 번은 범위 밖이다 (후보 %d개).", number, len(items))
        return 1
    chosen = items[number - 1]
    ledger_record(chosen, note or "사람이 반려 — 값어치 없음", bucket="rejected")
    logger.info("%d번 반려 기록: %s", number, chosen["title"])
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args and args[0] == "--implement-all":
        # 워크트리를 건드리는 모든 구현 경로는 락 뒤에서만 돈다.
        if not acquire_implement_lock():
            return EXIT_BUSY
        return run_implement_all()
    if args and args[0] == "--implement":
        # `--implement all` 도 받는다 — 버튼 콜백이 soda-implement:all 이라
        #  그대로 번역하면 이 꼴이 되기 쉽다.
        if len(args) >= 2 and args[1].lower() == "all":
            if not acquire_implement_lock():
                return EXIT_BUSY
            return run_implement_all()
        if len(args) < 2 or not args[1].isdigit():
            logger.error("사용법: daily_improve.py --implement <번호|all>")
            return 2
        if not acquire_implement_lock():
            return EXIT_BUSY
        return run_implement(int(args[1]))
    if args and args[0] == "--reject":
        if len(args) < 2 or not args[1].isdigit():
            logger.error("사용법: daily_improve.py --reject <번호> [이유]")
            return 2
        return run_reject(int(args[1]), " ".join(args[2:]))
    if args and args[0] == "--ledger":
        print(ledger_text())
        return 0
    if args and args[0] in ("--list", "-l"):
        if not PENDING_PATH.exists():
            print("대기 중인 후보 없음")
            return 1
        data = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
        print(f"({data.get('date','?')} 분석)")
        for i, it in enumerate(data.get("items", []), 1):
            print(f"{i}. [{it.get('impact','?')}/{it.get('difficulty','?')}] {it['title']}"
                  f"  — {it.get('file','?')}")
            title_ko = ko(it, "title")
            if title_ko and title_ko != (it.get("title") or "").strip():
                print(f"     → {title_ko}")
            why_ko = ko(it, "why")
            if why_ko:
                print(f"     → {why_ko}")
        return 0
    return run_proposal()


def _install_signal_handlers():
    """SIGTERM/SIGINT 을 SystemExit 으로 바꾼다.

    ⚠️ 파이썬 기본 동작은 SIGTERM 을 받으면 **finally 를 안 태우고** 죽는다.
       크론(openclaw)은 시간이 넘으면 이 스크립트를 그렇게 끊는데, 그러면
       reviewer 의 롤백 finally 가 안 돌아 **검토도 승인도 안 된 변경이 저장소에
       그대로 남는다.** 2026-09-13 에 그 상태로 8줄이 남는 걸 으로 확인했다.
       SystemExit 으로 바꾸면 스택이 풀리면서 롤백이 돈다.
    """
    import signal

    def _bye(signum, _frame):
        logger.warning("신호 %s 수신 — 정리하고 끝낸다.", signum)
        raise SystemExit(143 if signum == signal.SIGTERM else 130)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _bye)
        except (ValueError, OSError):
            pass


if __name__ == "__main__":
    _install_signal_handlers()
    sys.exit(main())
