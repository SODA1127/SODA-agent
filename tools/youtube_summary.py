#!/usr/bin/env python3
"""
YouTube 영상 요약 (Gemini)
Gemini가 YouTube URL을 직접 처리 — 다운로드 불필요

Usage:
  python youtube_summary.py <youtube_url> [--output-dir ~/Downloads/youtube] [--model gemini-2.5-pro]
  python youtube_summary.py "https://youtu.be/xxxx" "https://youtu.be/yyyy"
"""

import argparse
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_MODEL = "gemini-3.5-flash"
DEFAULT_OUT_DIR = Path.home() / "Downloads/youtube_summaries"


def get_api_key() -> str:
    for env in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        key = os.environ.get(env, "")
        if key and not key.startswith("AIzaSyB059u6"):
            return key
    try:
        env_path = Path("/Users/leekijung/Documents/git/SODA-agent/jobs/.env")
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                        v = v.strip()
                        if v and not v.startswith("AIzaSyB059u6"):
                            return v
    except Exception:
        pass
    return ""


def normalize_url(url: str) -> str:
    """youtu.be 단축 URL → 정규 URL 변환."""
    m = re.search(r"youtu\.be/([A-Za-z0-9_\-]+)", url)
    if m:
        return f"https://www.youtube.com/watch?v={m.group(1)}"
    return url


def video_id(url: str) -> str:
    m = re.search(r"[?&]v=([A-Za-z0-9_\-]+)", url)
    return m.group(1) if m else re.sub(r"[^\w]", "_", url)[-20:]


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()[:80]


PROMPT = """당신은 영상 내용을 체계적으로 정리하는 전문 요약 도우미입니다.
아래 YouTube 영상을 처음부터 끝까지 분석하여 완전한 노트를 작성해주세요.

## 작성 원칙
- 영상에서 다루는 모든 핵심 내용을 빠짐없이 기록
- 중요한 부분은 **굵게** 표시
- 비교/분류/대응 관계가 있으면 반드시 Markdown 표로 정리
- 예시, 사례, 데모는 구체적으로 기록
- 타임스탬프가 있으면 주요 섹션에 표기 (예: [02:30])

---

## 1. 영상 개요
(제목, 채널, 주제, 핵심 메시지 3~5문장)

## 2. 주요 개념 및 용어
(등장하는 개념/기술/용어를 정의와 함께 정리. 비교 가능한 항목은 표로)

| 항목 | 설명 | 비고 |
|------|------|------|

## 3. 핵심 내용 (상세)
(시간 순서대로 소주제별 구분. 각 섹션의 주요 내용, 설명, 예시를 상세히 기록)

## 4. 핵심 인사이트 / 주요 포인트
(영상에서 강조된 핵심 메시지, 인사이트, 결론을 bullet로 정리)

## 5. 액션 아이템 / 적용 방법
(시청자가 바로 적용할 수 있는 내용이나 다음 단계)

## 6. 전체 요약
(영상 전체를 300자 이상으로 서술 요약)
"""


def summarize(url: str, api_key: str, model: str, out_dir: Path) -> Path:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    norm_url = normalize_url(url)
    vid = video_id(norm_url)

    print(f"Gemini 분석 중: {norm_url}")

    # Gemini는 YouTube URL을 직접 처리
    response = client.models.generate_content(
        model=model,
        contents=[
            types.Part(
                file_data=types.FileData(
                    file_uri=norm_url,
                    mime_type="video/mp4",
                )
            ),
            PROMPT,
        ],
    )

    summary_text = response.text

    # 제목 추출 시도 (요약 첫 줄에서)
    first_line = summary_text.strip().splitlines()[0] if summary_text else vid
    title_match = re.search(r"[「【『](.+?)[」】』]|[*#]+\s*(.+)", first_line)
    title = title_match.group(1) or title_match.group(2) if title_match else vid
    title = title.strip()

    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M")
    out_path = out_dir / f"{ts}_{safe_filename(title)}.md"

    header = (
        f"# YouTube 요약\n\n"
        f"> URL: {norm_url}  \n"
        f"> 모델: {model}  \n"
        f"> 생성: {time.strftime('%Y-%m-%d %H:%M')}\n\n---\n\n"
    )
    out_path.write_text(header + summary_text, encoding="utf-8")
    print(f"저장됨: {out_path}")
    return out_path


def main():
    parser = argparse.ArgumentParser(description="YouTube 영상 Gemini 요약")
    parser.add_argument("urls", nargs="+", help="YouTube URL (여러 개 가능)")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUT_DIR),
                        help=f"저장 폴더 (기본값: {DEFAULT_OUT_DIR})")
    parser.add_argument("--model", default=DEFAULT_MODEL,
                        help=f"Gemini 모델 (기본값: {DEFAULT_MODEL})")
    args = parser.parse_args()

    api_key = get_api_key()
    if not api_key:
        print("GEMINI_API_KEY 또는 GOOGLE_API_KEY가 필요합니다.")
        sys.exit(1)

    out_dir = Path(args.output_dir).expanduser()

    for url in args.urls:
        try:
            summarize(url, api_key, args.model, out_dir)
        except Exception as e:
            print(f"실패 ({url}): {e}")


if __name__ == "__main__":
    main()
