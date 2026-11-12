# ⚠️ 이 머신의 `python3` 는 3.9 다. `int | None` 같은 PEP 604 표기는 3.10+ 라
#    런타임에 TypeError 가 난다. 이 파일은 89·124·160행에서 그 표기를 쓰는데,
#    89행은 **클래스 본문의 메서드 시그니처**라 import 가 아니라 `class` 문이
#    실행되는 순간 터진다. 그래서 daily_improve 가 `from core.reviewer import ...`
#    를 하는 _carry_out 안에서야 죽었고, 구현 5건이 전부 같은 예외로 실패했다
#    (2026-11-12). annotations 를 지연 평가로 바꿔 3.9 에서도 뜨게 한다.
#    daily_improve.py 도 같은 이유로 이 import 를 들고 있다.
from __future__ import annotations

import logging
import os
import subprocess
import requests
import re
from pathlib import Path
from typing import Dict, Optional, Callable

logger = logging.getLogger(__name__)

# 다음 시도 프롬프트에 실을 리뷰 본문의 최대 길이.
REVIEW_FEEDBACK_LIMIT = 3000

# ── 리뷰 백엔드 (2026-11-03) ─────────────────────────────────────────────────
#
# 기본값이 "claude" 다. 즉 머지 게이트는 이제 구독 OAuth 의 Opus 5.5 가 본다.
#
# ⚠️ 왜 바꿨나: 리뷰가 로컬 :8008 에만 매달려 있었다. 그 서버는 19.8GB 를
#    물고 있어서 수시로 내려가고, plist 는 `.disabled` 상태다. 서버가 없으면
#    review_code 가 _feedback_fallback 으로 떨어지고, 그건 fail-closed 설계라
#    "[Review 불가]" → 승인 거부 → **구현이 멀쩡해도 커밋이 안 된다.**
#    실제로 개선 루틴은 이 조합으로 9/15 이후 단 한 건도 적용하지 못했다.
#
# 리뷰는 판단 공정이라 분석과 같은 등급의 모델을 쓴다. 로컬로 되돌리려면
# SODA_REVIEW_BACKEND=local.
REVIEW_BACKEND = os.environ.get("SODA_REVIEW_BACKEND", "claude").strip().lower()
REVIEW_MODEL = os.environ.get("SODA_REVIEW_MODEL", "claude-opus-5-5").strip()

# "blocker" 바로 앞에 올 수 있는 부정 표현. 리뷰어가 **없다고 말한** 문장을
# 선언으로 오인하지 않기 위한 목록이다. 관사·복수·수량 표현을 사이에 허용한다
# (no blocker / no blockers / found no blocking issues / not a blocker /
#  zero blockers / without any blockers / there are no remaining blockers).
_NEGATION_BEFORE_BLOCKER = re.compile(
    r"\b(?:no|not|non|none|without|zero|free\s+of|lack\s+of|aren'?t|isn'?t|"
    r"didn'?t\s+find|found\s+no|see\s+no|have\s+no|there\s+(?:is|are)\s+no)\b"
    r"(?:\s+(?:a|an|any|the|other|more|remaining|further|real|actual|major|"
    r"critical|obvious|apparent|additional|new)\b)*"
    r"\s*$",
    re.IGNORECASE,
)


def _has_unnegated_blocker(text: str) -> bool:
    """'BLOCKER' 가 **선언으로** 쓰였는지. 부정된 언급뿐이면 False.

    머지 게이트라서 판단을 느슨하게 할 수 없다. 그래서 반대로 간다 —
    부정어가 바로 앞에 붙은 언급만 제외하고, **부정되지 않은 언급이 하나라도
    있으면 True**(=반려). 애매하면 반려 쪽이다.
    """
    for m in re.finditer(r"\bBLOCKERS?\b", text, re.IGNORECASE):
        before = text[:m.start()]
        # 같은 문장 안의 부정만 본다. 앞 문장의 'no' 가 넘어오면 안 된다.
        sentence_start = max(
            before.rfind("."), before.rfind("!"), before.rfind("?"),
            before.rfind("\n"), before.rfind(":"), before.rfind(";"),
        )
        clause = before[sentence_start + 1:]
        if not _NEGATION_BEFORE_BLOCKER.search(clause):
            return True
    return False


class Qwen38Reviewer:
    """Qwen 3.8-backed automatic code reviewer and self-healing engine (Ralph-Loop)."""

    # 리뷰 한 번에 허용할 시간(초).
    #
    # ⚠️ 예전 기본값은 900 이었다. 타임아웃이 **없던** 건 아니고 예산이 안 맞았다 —
    #    recursive_improve 는 max_attempts=3 이라 리뷰를 최대 세 번 부른다.
    #    900 × 3 = 2700초인데 이걸 돌리는 크론의 상한은 1200초다. 로컬 모델이
    #    느려지면 **크론이 루프 중간에 스크립트를 끊는다.** 그 시점엔 구현은
    #    끝났고 리뷰는 안 끝난 상태라, 검토도 승인도 안 된 변경이 작업트리에
    #    남는다(2026-09-13 에 실제로 그 상태를 봤다).
    #
    #    300 × 3 = 900초로 낮춰 리뷰만으로는 상한을 넘지 않게 했다.
    #
    # ⚠️ 다만 이것만으로 예산이 지켜지지는 **않는다.** 한 번의 시도는
    #    구현(SODA_LLM_TIMEOUT, 기본 420) + 리뷰(300) 이고 그게 최대 3회라
    #    최악의 경우는 여전히 1200초를 넘는다. 근본적으로는 루프 전체에 남은
    #    시간을 재는 예산이 있어야 한다. 지금은 _install_signal_handlers 의
    #    SIGTERM → SystemExit → 롤백이 마지막 안전망 역할을 한다.
    DEFAULT_REVIEW_TIMEOUT = int(os.environ.get("SODA_REVIEW_TIMEOUT", "300"))

    def __init__(
        self,
        repo_dir: Path,
        model: str = "mtplx-qwen38-27b-optimized-speed",
        api_url: str = "http://127.0.0.1:8008/v1/chat/completions",
        review_timeout: int | None = None,
    ):
        # ⚠️ 문자열로 넘어와도 Path 로 맞춘다. 안 그러면 폴백의 rglob 이 터진다
        self.repo_dir = Path(repo_dir)
        self.model = model
        self.api_url = api_url
        self.review_timeout = (
            review_timeout if review_timeout is not None else self.DEFAULT_REVIEW_TIMEOUT
        )

    def _feedback_fallback(self) -> str:
        """FeedbackLoop 센서로 프로그래매틱 검사 — Qwen 3.8 불가 시 폴백."""
        try:
            import sys
            sys.path.insert(0, str(self.repo_dir))
            from core.feedback import FeedbackLoop
            result = FeedbackLoop(self.repo_dir).run_sensors()
            if result.passed:
                logger.info("[Feedback Fallback] 센서 통과 — APPROVED 처리")
                return "APPROVED"
            issues = "\n".join(f"- {issue}" for issue in result.issues)
            logger.warning("[Feedback Fallback] 센서 실패:\n%s", issues)
            return f"[Feedback Fallback — Qwen 3.8 불가]\n{issues}"
        except Exception as e:
            # ⚠️ 여기서 APPROVED 를 주면 **리뷰가 아예 안 됐는데 통과**가 된다.
            #    검증이 조용히 무력화되는 게 제일 위험하다. 실패는 실패로 알린다.
            logger.error("[Feedback Fallback] 센서 실행 실패 (%s) — 리뷰 불가로 처리한다.", e)
            return f"[Review 불가] 센서 실행이 실패했습니다: {e}"

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            capture_output=True, text=True, cwd=str(self.repo_dir)
        )

    def _untracked_diff(self, path: str | None) -> str:
        """추적되지 않는 파일의 내용을 diff 형태로 만든다.

        ⚠️ 이게 없으면 머지 게이트가 뚫린다. `git diff HEAD` 는 untracked 파일을
           **아예 안 보여준다.** 신규 파일을 만드는 개선 항목은 구현이 성공해도
           diff 가 비고, _improve_loop 가 "이미 깨끗함" 으로 True 를 리턴해서
           리뷰를 한 번도 거치지 않고 커밋·푸시된다.
        """
        args = ["ls-files", "--others", "--exclude-standard"]
        if path:
            args += ["--", path]
        listed = self._git(*args)
        if listed.returncode != 0:
            logger.warning(
                "git ls-files failed (rc=%d): %s",
                listed.returncode, (listed.stderr or "").strip(),
            )
            return ""

        chunks = []
        for name in (listed.stdout or "").splitlines():
            name = name.strip()
            if not name:
                continue
            # --no-index 는 변경이 있으면 rc=1 로 끝난다. 정상이다.
            shown = self._git("diff", "--no-index", "--", "/dev/null", name)
            body = (shown.stdout or "").strip()
            if body:
                chunks.append(body)
            elif shown.returncode not in (0, 1):
                logger.warning(
                    "untracked diff failed for %s (rc=%d): %s",
                    name, shown.returncode, (shown.stderr or "").strip(),
                )
        return "\n".join(chunks)

    def get_git_diff(self, path: str | None = None) -> Optional[str]:
        """작업트리와 HEAD 의 차이를 돌려준다. untracked 파일도 포함한다.

        `path` 를 주면 그 경로로만 좁힌다. 개선 루프는 자기가 건드린 파일만
        리뷰받으면 되는데, 예전엔 작업트리 전체를 HEAD 와 비교했다. 관계없는
        WIP 가 BLOCKER 를 만들어 모든 시도를 막거나, 반대로 이번 구현이 아무것도
        바꾸지 않았는데 남아 있던 WIP 가 리뷰를 통과해 이번 변경인 것처럼
        승인되기도 했다. 덤으로 프롬프트도 작아져 리뷰 예산(300초)을 덜 먹는다.

        ⚠️ 반환값: 진짜로 차이가 없으면 '' 이고, **git 이 실패했으면 None** 이다.
           둘을 섞으면 안 된다. 실패를 '' 로 돌려주면 _improve_loop 가
           "이번 시도는 아무것도 안 바꿨다" 로 읽어 승인(True)해 버리고,
           롤백이 건너뛰어진 채 커밋·푸시까지 간다. 텍스트만 필요한 호출자는
           `diff or ''` 로 받으면 된다.
        """
        args = ["diff", "HEAD"]
        if path:
            args += ["--", path]
        result = self._git(*args)
        if result.returncode != 0:
            logger.warning(
                'git diff failed (rc=%d): %s',
                result.returncode, (result.stderr or "").strip(),
            )
            return None
        tracked = (result.stdout or "").strip()

        untracked = self._untracked_diff(path)
        if untracked:
            return f"{tracked}\n{untracked}".strip() if tracked else untracked
        return tracked

    def _review_via_claude(self, system_prompt: str, diff_text: str) -> str:
        """구독 OAuth `claude` CLI 로 리뷰를 받는다. 실패하면 raise.

        ⚠️ env 에서 ANTHROPIC_API_KEY 를 지운다 — 남아 있으면 종량 과금 키로
           붙는다. daily_improve.call_claude_cli 와 같은 이유, 같은 처리다.
        """
        env = os.environ.copy()
        env.pop("ANTHROPIC_API_KEY", None)
        result = subprocess.run(
            [
                "claude", "-p",
                f"{system_prompt}\n\nHere is the git diff:\n\n{diff_text}",
                "--output-format", "text", "--model", REVIEW_MODEL,
            ],
            capture_output=True, text=True,
            timeout=self.review_timeout, stdin=subprocess.DEVNULL, env=env,
        )
        # ⚠️ 한도 마커는 **실패했을 때 stderr 에서만** 찾는다.
        #    diff 나 리뷰 본문이 이 코드를 인용하면 stdout 에 마커가 섞여서,
        #    성공한 리뷰가 한도 도달로 오분류된다. daily_improve.call_claude_cli
        #    와 같은 이유, 같은 처리다.
        if result.returncode != 0:
            stderr_text = (result.stderr or "").strip()
            if "session limit" in stderr_text:
                raise RuntimeError("구독 세션 한도 도달")
            raise RuntimeError(
                f"claude CLI 실패 (code={result.returncode}): "
                f"{stderr_text[:300]}"
            )
        text = (result.stdout or "").strip()
        if not text:
            raise RuntimeError("claude CLI 리뷰 본문이 비었다")
        logger.info("[Reviewer] Claude 리뷰 성공 (model=%s)", REVIEW_MODEL)
        return text

    def review_code(self, diff_text: str) -> str:
        """코드 변경을 리뷰한다. 기본 백엔드는 구독 OAuth Claude, 대안은 로컬 Qwen."""
        if not diff_text:
            return "APPROVED"

        system_prompt = """You are a senior Python code reviewer acting as a MERGE GATE.
Analyze the following git diff of SODA-agent changes.

Your job is NOT to list every possible improvement. It is to decide one thing:
does this diff contain a defect serious enough to BLOCK the merge?

BLOCKER — only these justify rejection:
- Syntax errors, NameError/ImportError, or code that cannot run
- A clear logic bug that produces wrong behaviour on a realistic input
- Data loss, silent corruption, or a disabled safety/validation check
- A security hole (command/SQL injection, leaked secret, path traversal)
- A breaking change to an existing public API or test

NOT a blocker — never reject for these:
- Style, naming, formatting, comment or docstring wording
- Missing tests, missing type hints, missing docs
- Performance that is merely suboptimal but not pathological
- Refactoring suggestions, "consider using X instead", architectural taste
- Pre-existing problems that this diff did not introduce
- Hypothetical edge cases with no realistic trigger

Output format — follow EXACTLY:

If there is no BLOCKER, output ONLY the word:
APPROVED

Otherwise, list ONLY the blockers, each as:
BLOCKER
- File & Line/Range:
- Problem:
- Suggested Fix:

When in doubt, approve. A merely imperfect change that works is APPROVED."""

        if REVIEW_BACKEND == "claude":
            try:
                return self._review_via_claude(system_prompt, diff_text)
            except Exception as e:
                # ⚠️ 여기서 로컬로 **조용히** 내려가지 않는다. 로컬은 보통 꺼져
                #    있고, 꺼진 걸 또 때리면 300초를 더 태우고 결국
                #    _feedback_fallback 으로 떨어진다. 바로 센서 폴백으로 간다.
                logger.warning(
                    "[Reviewer] Claude 리뷰 실패: %s. FeedbackLoop 폴백으로 전환.", e
                )
                return self._feedback_fallback()

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Here is the git diff:\n\n{diff_text}"}
            ],
            "temperature": 0.1,
            # ⚠️ 이 모델은 추론 모델이라 생성 토큰을 thinking 에 먼저 쓴다.
            #    thinking 을 끄지 않으면 본문 없이 한도만 채우고 끝난다
            #    (같은 함정을 clobot 의 뉴스 요약에서 먼저 겪었다).
            "max_tokens": 4096,
            "reasoning_effort": "none",
            "chat_template_kwargs": {"enable_thinking": False},
        }
        
        try:
            res = requests.post(self.api_url, json=payload, timeout=self.review_timeout)
            res.raise_for_status()
            data = res.json()
            msg = data["choices"][0]["message"]
            
            # ⚠️ 추론 모델 폴백: content 가 비어 있으면 reasoning_content 를 본다.
            text = (msg.get("content") or msg.get("reasoning_content") or "").strip()
            
            if not text:
                raise RuntimeError(f"본문이 비었다 (usage={data.get('usage')})")
            return text
        except Exception as e:
            logger.warning("[Reviewer] Qwen 3.8 호출 실패: %s. FeedbackLoop 폴백으로 전환.", e)
            return self._feedback_fallback()

    @staticmethod
    def is_approved(review_result: str) -> bool:
        """리뷰 본문을 승인/반려로 판정한다.

        ⚠️ fail-closed 로 설계했다. 승인은 **명시적인 APPROVED** 일 때만 준다.
           폴백이 돌려주는 '[Review 불가] ...' 같은 문자열은 BLOCKER 단어가
           없다고 통과시키면 안 된다 — 리뷰가 아예 안 된 건데 통과가 된다.
        """
        if not review_result:
            return False

        text = review_result.strip()

        # BLOCKER 가 하나라도 **선언**됐으면 무조건 반려.
        #
        # ⚠️ 예전엔 `\bBLOCKER\b` 단순 매치였다. 그래서 리뷰어가
        #    "found no blocker" / "No blockers found" 처럼 **없다고 말한 문장**도
        #    선언으로 읽어 멀쩡한 변경을 반려했다(2026-11-09 실행에서 실측 —
        #    구현+리뷰 한 사이클을 헛썼다. 운이 나쁘면 max_attempts 를 다 소진해
        #    통과할 변경이 실패로 끝난다).
        #
        #    그렇다고 매치를 느슨하게 풀면 안 된다 — 여긴 머지 게이트다.
        #    그래서 **부정어가 앞에 붙은 언급만** 선언에서 제외하고,
        #    부정되지 않은 언급이 하나라도 있으면 그대로 반려한다(fail-closed).
        if _has_unnegated_blocker(text):
            return False

        # 'NOT APPROVED' 류가 부분 문자열로 통과하는 걸 막는다.
        if re.search(r"\bNOT\s+APPROVED\b", text, re.IGNORECASE):
            return False

        # **독립된 한 줄**이 APPROVED 여야 한다. 줄 위치는 따지지 않는다.
        #
        # ⚠️ 예전엔 "첫 비어 있지 않은 줄" 이어야 했다. 그런데 리뷰 모델은
        #    판정 앞에 서두를 붙이는 습관이 있다 — 2026-11-09 실행에서
        #    "I've checked the diff ... and found no blocker.\n\nAPPROVED" 가
        #    그래서 반려됐고, 구현+리뷰 한 사이클을 헛썼다.
        #
        # ⚠️ 반대로 "마지막 줄" 로 바꾸면 **판정을 먼저 쓰고 설명을 붙이는**
        #    형태("APPROVED\n\nNo blockers found.")가 깨진다. 그건 지금 통과한다.
        #    두 순서를 다 받으려면 위치를 보지 말아야 한다.
        #
        #    느슨해진 게 아니다. 승인은 여전히 **APPROVED 만 있는 줄**이어야 하고
        #    ("I would say APPROVED but ..." 는 통과하지 않는다), 위의 BLOCKER
        #    선언 검사와 NOT APPROVED 검사가 그대로 앞을 막는다. 문제가 있으면
        #    리뷰 프롬프트가 BLOCKER 형식을 요구하므로 거기 걸린다.
        for line in text.splitlines():
            cleaned = line.strip().strip("*`_#.! \t")
            if cleaned.upper() == "APPROVED":
                return True
        return False

    # ── 되돌리기 ────────────────────────────────────────────────────────
    #
    # ⚠️ 왜 필요한가 — 예전엔 루프가 실패해도 **작업 트리를 그대로 뒀다.**
    #    텔레그램엔 "⚠️ 실패" 가 뜨는데 저장소엔 검토도 승인도 안 된 변경이
    #    수백 줄 남는다. 알림만 보는 사람은 아무 일도 없었다고 믿는다.
    #    실제로 2026-09-13 실행에서 316줄이 남았고, 그 안엔 이 기계에만
    #    맞는 절대경로(/opt/homebrew/bin/python3.14)와, 리뷰어 본인이
    #    "더 취약하다" 며 반려한 _parse 정규식 재작성이 섞여 있었다.
    #
    # ⚠️ HEAD 로 되돌리면 **안 된다.** 이 저장소엔 늘 다른 작업의 커밋 안 된
    #    변경이 깔려 있다(그때 610줄). 그래서 실행 직전 상태를 패치로 떠 두고
    #    거기로 돌린다. 되돌리는 대상도 **이번 실행이 건드린 파일로만** 한정한다.
    #
    # ⚠️ 추적 안 되는 새 파일을 통째로 지우지는 않는다 — 일지(docs/journal/*.md)가
    #    거기 있고, 그건 실패했어도 남겨야 하는 기록이다. 예외는 하나: 개선
    #    항목 자신의 대상 파일(chosen_item['file'])이 실행 전에 없었고 반려됐다면
    #    그 파일만 recursive_improve 가 지운다. 반려된 신규 파일이 남으면
    #    다음 실행에서 untracked 로 눌러앉는다.

    def _snapshot_worktree(self) -> Optional[str]:
        """실행 직전의 `git diff HEAD` 를 통째로 떠 둔다."""
        try:
            r = subprocess.run(
                ["git", "diff", "HEAD"],
                capture_output=True, text=True, cwd=str(self.repo_dir), check=True,
            )
            return r.stdout
        except Exception as e:
            logger.warning("[Rollback] 스냅샷 실패 (%s) — 되돌리기 없이 진행한다.", e)
            return None

    @staticmethod
    def _files_in_patch(patch: str) -> set:
        return {
            ln.split(" b/", 1)[1].strip()
            for ln in patch.splitlines()
            if ln.startswith("diff --git ") and " b/" in ln
        }

    @staticmethod
    def _hunks_for(patch: str, files: set) -> str:
        out, keep = [], False
        for ln in patch.splitlines(keepends=True):
            if ln.startswith("diff --git "):
                keep = any(ln.rstrip().endswith(f"b/{f}") for f in files)
            if keep:
                out.append(ln)
        return "".join(out)

    def _rollback_worktree(self, before: Optional[str]) -> bool:
        """실행 직전 상태로 되돌린다. 건드린 파일만."""
        if before is None:
            logger.warning("[Rollback] 스냅샷이 없어 되돌리지 못했다. 변경이 남아 있다.")
            return False

        after = self._snapshot_worktree() or ""
        if after == before:
            logger.info("[Rollback] 바뀐 게 없다 — 되돌릴 것 없음.")
            return True

        touched = self._files_in_patch(before) | self._files_in_patch(after)
        if not touched:
            return True

        import tempfile
        try:
            for f in sorted(touched):
                subprocess.run(
                    ["git", "checkout", "HEAD", "--", f],
                    capture_output=True, text=True, cwd=str(self.repo_dir),
                )
            restore = self._hunks_for(before, touched)
            if restore.strip():
                patch_path: Optional[str] = None
                try:
                    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False) as fh:
                        patch_path = fh.name
                        fh.write(restore)
                    r = subprocess.run(
                        ["git", "apply", patch_path],
                        capture_output=True, text=True, cwd=str(self.repo_dir),
                    )
                finally:
                    # ⚠️ delete=False 라 직접 지우지 않으면 /tmp 에 패치가 쌓인다.
                    if patch_path is not None:
                        try:
                            os.unlink(patch_path)
                        except FileNotFoundError:
                            pass
                if r.returncode != 0:
                    logger.error("[Rollback] 패치 복원 실패: %s", r.stderr.strip()[:400])
                    return False

            now = self._snapshot_worktree() or ""
            if now == before:
                logger.info("[Rollback] 실행 직전 상태로 되돌렸다 (%d개 파일).", len(touched))
                return True
            logger.error("[Rollback] 되돌렸으나 실행 전과 다르다. 손으로 확인하라.")
            return False
        except Exception as e:
            logger.error("[Rollback] 되돌리기 중 오류: %s", e)
            return False

    def _remove_new_target(self, target: Optional[str]) -> None:
        """반려된 개선이 새로 만든 대상 파일을 지운다. 그 파일 하나만."""
        if not target:
            return
        try:
            repo_root = self.repo_dir.resolve()
            path = (self.repo_dir / target).resolve()
            # 저장소 밖(절대경로, '..')은 건드리지 않는다.
            if path == repo_root or repo_root not in path.parents:
                logger.warning("[Rollback] 저장소 밖 경로라 지우지 않는다: %s", target)
                return
            if path.is_dir():
                return
            path.unlink(missing_ok=True)
            logger.info("[Rollback] 반려된 신규 파일 삭제: %s", target)
        except Exception as e:
            logger.error("[Rollback] 신규 파일 삭제 실패 (%s): %s", target, e)

    def recursive_improve(
        self,
        chosen_item: dict,
        snapshot: str,
        implement_fn: Callable[[dict, str], bool],
        max_attempts: int = 3
    ) -> bool:
        """Runs a self-healing loop: Implements, reviews with Qwen 3.8, and auto-fixes issues recursively."""
        before_patch = self._snapshot_worktree()
        # 대상 파일이 실행 전에 있었는지 기록한다. 없었는데 반려되면 지워야 한다.
        target_file = chosen_item.get("file")
        existed_before = (
            (self.repo_dir / target_file).exists() if target_file else True
        )
        approved = False
        try:
            approved = self._improve_loop(
                chosen_item, snapshot, implement_fn, max_attempts
            )
            return approved
        finally:
            # ⚠️ 성공(승인)이 아닌 **모든** 출구에서 되돌린다 — 반려도, 예외도,
            #    SIGTERM 도. 크론은 긴 실행을 중간에 끊는데, 예전엔 그때 남은
            #    변경이 그대로 저장소에 눌러앉았다. 텔레그램엔 실패가 뜨는데
            #    코드는 바뀌어 있는 상태가 제일 위험하다.
            if not approved:
                self._rollback_worktree(before_patch)
                if not existed_before:
                    self._remove_new_target(target_file)

    def _improve_loop(
        self,
        chosen_item: dict,
        snapshot: str,
        implement_fn: Callable[[dict, str], bool],
        max_attempts: int,
    ) -> bool:
        attempt = 1
        current_description = chosen_item.get("description", "")

        while attempt <= max_attempts:
            logger.info("[Ralph-Loop] Attempt %d/%d for: %s", attempt, max_attempts, chosen_item['title'])

            # 1. Run implementation
            success = implement_fn(chosen_item, snapshot)
            if not success:
                logger.error("[Ralph-Loop] Implementation failed (attempt %d/%d).", attempt, max_attempts)
                if attempt >= max_attempts:
                    logger.error("[Ralph-Loop] Max attempts reached — giving up.")
                    return False
                chosen_item["description"] = (
                    f"{current_description}\n\n"
                    f"🚨 PREVIOUS ATTEMPT ({attempt}) PRODUCED INVALID PYTHON AND WAS REJECTED.\n"
                    f"Output the COMPLETE, syntactically valid file. Close every string and bracket."
                )
                attempt += 1
                continue

            # 2. Get diff and review with Qwen 3.8
            #    이 시도가 건드린 파일로만 좁힌다. 남아 있는 다른 WIP 는 이번
            #    변경이 아니므로 머지 게이트가 볼 대상이 아니다.
            target_path = chosen_item.get("file")
            diff = self.get_git_diff(target_path)
            if diff is None:
                # ⚠️ git 실패는 '변경 없음' 이 아니다. 무엇이 바뀌었는지 모르는
                #    채로 승인하면 안 된다. False 로 나가면 recursive_improve 의
                #    finally 가 롤백한다.
                logger.error(
                    "[Ralph-Loop] git diff failed for %s — cannot verify changes, treating as NOT approved.",
                    target_path or "working tree",
                )
                return False
            if not diff:
                logger.info(
                    "[Ralph-Loop] No changes detected in %s — this attempt changed nothing.",
                    target_path or "working tree",
                )
                return True

            logger.info("[Ralph-Loop] Requesting Code Review from Qwen 3.8 (%s)...", self.model)
            review_result = self.review_code(diff)
            logger.info("=== Qwen 3.8 Review (Attempt %d) ===\n%s\n=================================", attempt, review_result)

            if self.is_approved(review_result):
                logger.info("[Ralph-Loop] Code APPROVED by Qwen 3.8 (no blockers)!")
                return True

            # 3. Code has issues, prepare auto-fix prompt for next iteration
            logger.warning("[Ralph-Loop] Qwen 3.8 identified BLOCKER(s). Injecting feedback for auto-fix...")
            # ⚠️ 리뷰 본문을 통째로 실으면 시도를 거듭할수록 프롬프트가 눈덩이처럼
            #    커진다. 2026-09-13 에 2번째 시도의 한 호출이 34분 걸려 크론 상한
            #    (20분)을 넘겼다. 앞부분만 싣는다 — 지적은 대개 위에 몰려 있다.
            trimmed = review_result[:REVIEW_FEEDBACK_LIMIT]
            if len(review_result) > REVIEW_FEEDBACK_LIMIT:
                trimmed += "\n…(이하 생략)"
            chosen_item["description"] = (
                f"{current_description}\n\n"
                f"🚨 RESOLVE ONLY THE FOLLOWING MERGE BLOCKERS IDENTIFIED BY QWEN 3.8 (Attempt {attempt}).\n"
                f"Do not refactor anything else; change the minimum needed to clear them:\n"
                f"{trimmed}"
            )
            attempt += 1

        logger.error("[Ralph-Loop] Max attempts reached without Qwen 3.8 approval.")
        return False


# 예전 이름으로 import 하는 코드가 남아 있어도 깨지지 않게 별칭을 둔다.
GemmaReviewer = Qwen38Reviewer
