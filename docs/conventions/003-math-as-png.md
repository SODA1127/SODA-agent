# Math As PNG Convention

## 규칙
수식이 중요한 답(수학 풀이, 검산, 오답 설명)은 텍스트 LaTeX 대신 **PNG 이미지로 그려서** 보여 준다.

## 방법
- 도구: `python3 ~/.local/share/mathpng/mathpng.py OUT.png "줄1" "줄2" ...`
  - 줄 안에 `$인라인$`, `$$블록$$` 수식을 섞어 쓴다.
  - 기본은 어두운 배경(터미널과 맞춤). 옵션: `--light`, `--width N`.
  - KaTeX(CDN) + 헤드리스 Chrome으로 그리고 여백을 자동으로 자른다.
- 만든 PNG를 이미지 읽기 도구로 읽으면 cmux 대화창 안에 미리보기로 보인다.
- 핵심 수식만 한 장으로 묶는다. 옵시디언 노트 본문은 그대로 `$…$` LaTeX로 쓴다.

## 금지
- 수식을 보여 주려고 `cmux markdown`, `cmux open`, 브라우저 분할 창, tmux 패널을 띄우지 않는다.
- 사용자가 명시적으로 거부했다 (2026-12-18).
