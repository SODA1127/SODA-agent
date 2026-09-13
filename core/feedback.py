import subprocess
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


@dataclass
class SensorResult:
    passed: bool
    output: str
    issues: List[str] = field(default_factory=list)


class FeedbackLoop:
    """Martin Fowler의 Guide + Sensor 피드백 루프 구현.

    Guide  — 생성 전/중에 올바른 방향을 안내 (EvaluatorAgent.guide() 에서 담당)
    Sensor — 생성 후 잘못된 결과를 자동 감지 (이 클래스)
    """

    # 에이전트가 생성하면 안 되는 임시 파일 패턴 (구조 드리프트 감지)
    FORBIDDEN_PATTERNS = ["temp_*", "*_new.*", "*_old.*", "*_backup.*", "*_fix.*"]
    EXCLUDE_DIRS = {".git", "venv", "__pycache__", "node_modules", ".tox"}

    def __init__(self, project_root: Optional[Path] = None):
        # ⚠️ Path() 로 감싼다. 문자열을 받으면 rglob 도 `/` 도 못 써서
        #    센서가 통째로 TypeError 로 죽는다 — reviewer.py 가 같은 버그를 앓았다.
        self.root = Path(project_root) if project_root else Path(__file__).parent.parent

    def run_sensors(self) -> SensorResult:
        """모든 센서를 실행하고 통합 결과 반환."""
        all_issues: List[str] = []
        all_output: List[str] = []

        for sensor in [self._check_structure_drift, self._check_python_syntax, self._run_tests, self._check_doc_drift]:
            result = sensor()
            if not result.passed:
                all_issues.extend(result.issues)
                all_output.append(result.output)

        return SensorResult(
            passed=len(all_issues) == 0,
            output="\n".join(all_output),
            issues=all_issues,
        )

    # ── Individual sensors ──────────────────────────────────────────────────

    def _check_python_syntax(self) -> SensorResult:
        """모든 파이썬 파일의 문법 검사 (ast.parse)."""
        import ast
        errors: List[str] = []
        for p in self.root.rglob("*.py"):
            if any(part in self.EXCLUDE_DIRS for part in p.parts):
                continue
            try:
                file_content = p.read_text(encoding="utf-8")
                ast.parse(file_content, filename=str(p))
            except SyntaxError as e:
                errors.append(f"{p.relative_to(self.root)}: {e}")
            except Exception as e:
                pass

        if errors:
            return SensorResult(
                passed=False,
                output=f"Python syntax error detected:\n" + "\n".join(errors),
                issues=[f"SyntaxError: {err}" for err in errors],
            )
        return SensorResult(passed=True, output="Python Syntax: OK")

    def _check_structure_drift(self) -> SensorResult:
        """임시/백업 파일 존재 감지 (구조 드리프트)."""
        violations: List[str] = []
        for pattern in self.FORBIDDEN_PATTERNS:
            for found in self.root.rglob(pattern):
                if not any(part in self.EXCLUDE_DIRS for part in found.parts):
                    violations.append(str(found.relative_to(self.root)))

        if violations:
            return SensorResult(
                passed=False,
                output=f"Structure drift — forbidden files: {violations}",
                issues=[f"Forbidden file detected: {v}" for v in violations],
            )
        return SensorResult(passed=True, output="Structure: OK")

    def _run_tests(self) -> SensorResult:
        """pytest 실행 (tests/ 디렉토리가 있을 때만)."""
        tests_dir = self.root / "tests"
        if not tests_dir.exists():
            return SensorResult(passed=True, output="Tests: skipped (no tests/ dir)")

        try:
            # ⚠️ 시스템의 'python3' 대신 현재 실행 중인 인터프리터를 사용하여 
            #    pytest 모듈 누락(버전 불일치) 문제를 방지합니다.
            result = subprocess.run(
                [sys.executable, "-m", "pytest", str(tests_dir), "-v", "--tb=short", "-q"],
                capture_output=True,
                text=True,
                cwd=str(self.root),
                timeout=60,
            )
            passed = result.returncode == 0
            output = (result.stdout + result.stderr).strip()
            return SensorResult(
                passed=passed,
                output=f"Tests:\n{output}",
                issues=[] if passed else ["Test suite failed"],
            )
        except subprocess.TimeoutExpired:
            return SensorResult(passed=False, output="Tests timed out", issues=["Test timeout"])
        except FileNotFoundError:
            return SensorResult(passed=True, output="Tests: pytest not found, skipped")

    def _check_doc_drift(self) -> SensorResult:
        """AGENTS.md에 명시된 파일이 실제로 존재하는지 검사 (문서 드리프트)."""
        agents_md = self.root / "AGENTS.md"
        if not agents_md.exists():
            return SensorResult(passed=True, output="DocDrift: AGENTS.md not found, skipped")

        text = agents_md.read_text(encoding="utf-8")

        # ⚠️ 자리표시자(<, >)가 든 토큰은 오탐 방지를 위해 명시적으로 제외한다.
        #    `skills/<category>/<name>/SKILL.md` 같은 패턴은 실제 파일이 아니다.
        mentioned = []
        for match in re.findall(r"`([\w./<>|-]+\.\w+)`", text):
            if "<" in match or ">" in match or "{" in match or "|" in match:
                continue
            # 경로(/ 포함)만 본다. 맨이름은 어느 폴더 걸 말하는지 알 수 없어 오탐이 많다.
            if "/" in match:
                mentioned.append(match)

        missing = [f for f in dict.fromkeys(mentioned) if not (self.root / f).exists()]

        if missing:
            return SensorResult(
                passed=False,
                output=f"Doc drift — files in AGENTS.md but missing: {missing}",
                issues=[f"Missing file referenced in AGENTS.md: {f}" for f in missing],
            )
        return SensorResult(passed=True, output="DocDrift: OK")
