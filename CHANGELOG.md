# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [0.2.0] — 2026-06-24

### Fixed
- **Gemini URL bug** (`core/agents/base.py`): Fixed hardcoded `key=***}` → `key={api_key}` in `_execute_gemini()`. API key was never sent to Gemini API, making Gemini backend completely non-functional.
- **Evaluator `_parse()` exception handling** (`core/agents/evaluator.py`): Added `try/except` around `_parse()` to gracefully handle `KeyError`/`AttributeError` when LLM returns unexpected format. Previously could crash with unhandled exceptions.
- **TypedResult debuggability** (`core/agents/result.py`): Added `unwrap_or_raise()` and `__repr__()` methods for better error messages and debugging.

### Added
- **Full test suite** (`tests/`): 31 unit tests across 7 test files covering all core modules:
  - `test_result.py` — TypedResult behavior (8 tests)
  - `test_evaluator.py` — EvaluationResult and _parse() (6 tests)
  - `test_planner.py` — SprintContract (3 tests)
  - `test_config.py` — HarnessConfig validation (5 tests)
  - `test_base.py` — BaseAgent and decorators (5 tests)
  - `test_harness.py` — SprintResult and state machine (4 tests)
  - `test_skill_manager.py` — SkillManager operations (6 tests)
- **README**: Added test documentation with coverage table.

### Changed
- `EvaluationResult`: `passed` and `score` are now required positional arguments (no defaults) for clarity.
- `SprintContract`: `status` defaults to `"draft"` (was `"active"`).
