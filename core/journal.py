from datetime import datetime
from pathlib import Path
from typing import Optional, List
import re


class Journal:
    """작업 일지 — 스프린트 결과와 Lesson Learned를 날짜별로 기록."""

    def __init__(self, project_root: Optional[Path] = None):
        self.root = project_root or Path(__file__).parent.parent
        self.journal_dir = self.root / "docs" / "journal"

    # ── Public API ──────────────────────────────────────────────────────────

    def write_sprint(
        self,
        goal: str,
        state: str,
        attempts: int,
        score: Optional[int] = None,
        issues: Optional[List[str]] = None,
        feedback: Optional[str] = None,
        lessons: Optional[List[str]] = None,
        agent: str = "Harness",
    ) -> Path:
        """스프린트 완료 후 자동 일지 작성."""
        now = datetime.now()
        entry = self._format_sprint_entry(
            now=now,
            goal=goal,
            state=state,
            attempts=attempts,
            score=score,
            issues=issues or [],
            feedback=feedback or "",
            lessons=lessons or [],
            agent=agent,
        )
        return self._append(now, entry)

    def record(self, goal: str, contract, implementation: str, evaluation, success: bool,
               extra: Optional[dict] = None) -> Path:
        """하네스에서 호출하는 레거시 record() 호환 메서드.

        ``extra``: 레포 스프린트의 추가 항목(branch, stop_reason, rounds,
        tool_calls, handoffs, attempts, output, diff_stat, report). 표에 행으로
        붙고 diff_stat 은 코드 블록으로, report 는 본문으로 붙는다.
        """
        now = datetime.now()
        state = "done" if success else "failed"
        attempts = 0
        score = None
        issues: List[str] = []
        feedback = ""
        lessons: List[str] = []

        if evaluation is not None:
            score = evaluation.score
            issues = evaluation.issues
            feedback = evaluation.feedback

        # Build lessons from contract steps if available
        if contract is not None and hasattr(contract, 'steps'):
            lessons = [f"Step: {s}" for s in contract.steps[:3]]  # top 3

        entry = self._format_sprint_entry(
            now=now,
            goal=goal,
            state=state,
            attempts=attempts,
            score=score,
            issues=issues,
            feedback=feedback,
            lessons=lessons,
            agent="Harness",
        )
        if extra:
            entry = self._with_extra(entry, extra)
        return self._append(now, entry)

    @staticmethod
    def _with_extra(entry: str, extra: dict) -> str:
        rows = "".join(
            f"| {k} | {str(v).replace('|', '/').replace(chr(10), ' ')} |\n"
            for k, v in extra.items() if k not in ("diff_stat", "report") and v is not None
        )
        # 표는 '| 시도 횟수 |' 행 다음에 끝난다. 그 뒤에 행을 끼운다.
        anchor = entry.find("| 시도 횟수 |")
        if anchor >= 0:
            line_end = entry.index("\n", anchor) + 1
            entry = entry[:line_end] + rows + entry[line_end:]
        stat = extra.get("diff_stat")
        if stat:
            entry += f"\n**Diff stat:**\n```\n{stat}\n```\n"
        report = extra.get("report")
        if report:
            entry += f"\n**Report:**\n\n{report}\n"
        return entry

    def write_lesson(self, title: str, context: str, lesson: str, action: str = "") -> Path:
        """수동으로 Lesson Learned 기록 (에이전트 또는 사용자가 직접 호출)."""
        now = datetime.now()
        action_block = f"\n**다음에 할 것:**\n{action}" if action else ""
        entry = (
            f"\n---\n"
            f"### 💡 {now.strftime('%H:%M')} — Lesson Learned: {title}\n\n"
            f"**맥락:** {context}\n\n"
            f"**배운 점:** {lesson}"
            f"{action_block}\n"
        )
        return self._append(now, entry)

    def write_note(self, note: str, tag: str = "📝") -> Path:
        """짧은 메모 기록."""
        now = datetime.now()
        entry = f"\n---\n### {tag} {now.strftime('%H:%M')} — {note}\n"
        return self._append(now, entry)

    def today(self) -> Optional[Path]:
        """오늘 일지 파일 경로 반환 (없으면 None)."""
        path = self._today_path()
        return path if path.exists() else None

    # ── Internal ───────────────────────────────────────────────────────────

    def _append(self, now: datetime, entry: str) -> Path:
        path = self._today_path(now)
        path.parent.mkdir(parents=True, exist_ok=True)

        if not path.exists():
            header = (
                f"# 작업 일지 — {now.strftime('%Y년 %m월 %d일')}\n\n"
                f"> SODA-agent 자동 기록\n"
            )
            path.write_text(header, encoding="utf-8")

        with path.open("a", encoding="utf-8") as f:
            f.write(entry)

        return path

    def _today_path(self, now: Optional[datetime] = None) -> Path:
        now = now or datetime.now()
        return self.journal_dir / f"{now.strftime('%Y-%m-%d')}.md"

    def _format_sprint_entry(
        self,
        now: datetime,
        goal: str,
        state: str,
        attempts: int,
        score: Optional[int],
        issues: List[str],
        feedback: str,
        lessons: List[str],
        agent: str,
    ) -> str:
        icon = "✅" if state == "done" else "❌"
        score_str = f" (score: {score}/100)" if score is not None else ""
        issues_block = (
            "\n**Issues:**\n" + "\n".join(f"- {i}" for i in issues)
            if issues else ""
        )
        lessons_block = (
            "\n**Lesson Learned:**\n" + "\n".join(f"- {l}" for l in lessons)
            if lessons else ""
        )
        feedback_block = (
            f"\n**Feedback:**\n{feedback}"
            if feedback and state != "done" else ""
        )

        return (
            f"\n---\n"
            f"### {icon} {now.strftime('%H:%M')} — {goal}\n\n"
            f"| 항목 | 값 |\n"
            f"|------|----|\n"
            f"| 에이전트 | {agent} |\n"
            f"| 결과 | {state}{score_str} |\n"
            f"| 시도 횟수 | {attempts} |\n"
            f"{issues_block}"
            f"{feedback_block}"
            f"{lessons_block}\n"
        )
