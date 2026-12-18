#!/usr/bin/env python3
"""
Ajou Portfolio Lecture Downloader + Gemini Summarizer
Usage:
  python ajou_downloader.py <url> [--cookies "PHPSESSID=xxx; ..."]
  python ajou_downloader.py https://portfolio.ajou.ac.kr/em/643f50a8ad83e
"""

import argparse
import os
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BASE_DIR = Path.home() / "Downloads/ajou_lectures"
DEFAULT_MODEL = "gemini-3.5-flash"

def get_api_key() -> str:
    # 1. Try GEMINI_API_KEY from env
    key = os.environ.get("GEMINI_API_KEY", "")
    if key and not key.startswith("AIzaSyB059u6"):
        return key
    
    # 2. Try GOOGLE_API_KEY from env
    key = os.environ.get("GOOGLE_API_KEY", "")
    if key and not key.startswith("AIzaSyB059u6"):
        return key

    # 3. Try to load from jobs/.env in the project
    try:
        env_path = Path("/Users/leekijung/Documents/git/SODA-agent/jobs/.env")
        if env_path.exists():
            content = env_path.read_text(encoding="utf-8")
            for line in content.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip()
                    if k in ("GEMINI_API_KEY", "GOOGLE_API_KEY") and v and not v.startswith("AIzaSyB059u6"):
                        return v
    except Exception:
        pass

    # 4. Try parsing ~/.zshrc
    try:
        zshrc = Path.home() / ".zshrc"
        if zshrc.exists():
            content = zshrc.read_text(encoding="utf-8")
            for line in content.splitlines():
                match = re.search(r'export\s+(GOOGLE_API_KEY|GEMINI_API_KEY)\s*=\s*["\']?([^"\']+)["\']?', line)
                if match:
                    val = match.group(2)
                    if val and not val.startswith("AIzaSyB059u6"):
                        return val
    except Exception:
        pass

    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""

GEMINI_API_KEY = get_api_key()


def fetch_content_xml(content_id: str) -> ET.Element:
    url = f"https://portfolio.ajou.ac.kr/viewer/ssplayer/uniplayer_support/content.php?content_id={content_id}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req) as resp:
        return ET.fromstring(resp.read())


def parse_metadata(root: ET.Element) -> tuple[str, str, str]:
    title_el = root.find(".//title")
    title = title_el.text.strip() if title_el is not None and title_el.text else "lecture"
    media_el = root.find(".//main_media")
    filename = media_el.text.strip() if media_el is not None and media_el.text else "screen.mp4"

    cdn_url = ""
    # 1순위: method=progressive target=all 템플릿
    for uri_el in root.findall(".//media_uri"):
        if uri_el.get("method") == "progressive" and uri_el.get("target") == "all":
            cdn_url = (uri_el.text or "").strip().replace("[MEDIA_FILE]", filename)
            break

    # 2순위: 속성 없는 직접 URL — commonscdn screen.mp4 우선
    if not cdn_url:
        uris = [
            (uri_el.text or "").strip()
            for uri_el in root.findall(".//media_uri")
            if uri_el.text
        ]
        for u in uris:
            if "commonscdn" in u and "screen.mp4" in u:
                cdn_url = u
                break
        if not cdn_url:
            for u in uris:
                if "commonscdn" in u:
                    cdn_url = u
                    break
        if not cdn_url and uris:
            cdn_url = uris[0]

    return title, filename, cdn_url


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()


def extract_subject(title: str) -> str:
    # "언어란 무엇인가 10주차 3강" → "언어란 무엇인가"
    match = re.search(r'\s+\d+주차|\s+\d+강|\s+\d+차시', title)
    if match:
        return title[:match.start()].strip()
    return title.strip()


SUBJECT_OVERRIDE = ""  # --subject 로 지정 (제목이 "2025-11-04 18-38-51" 같은 녹화 시각뿐일 때)


def subject_dir(title: str) -> Path:
    subject = SUBJECT_OVERRIDE or extract_subject(title)
    path = BASE_DIR / subject
    path.mkdir(parents=True, exist_ok=True)
    return path


def download_video(content_id: str, filename: str, cdn_url: str, title: str, cookies: str = "") -> Path:
    out_path = subject_dir(title) / f"{safe_filename(title)}.mp4"

    if out_path.exists():
        print(f"이미 존재함: {out_path}")
        return out_path

    print(f"다운로드 중: {cdn_url}")

    cmd = [
        "curl", "-L", "--progress-bar",
        "-H", f"Referer: https://portfolio.ajou.ac.kr/em/{content_id}",
        "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36",
        "-o", str(out_path),
    ]
    if cookies:
        cmd += ["-b", cookies]
    cmd.append(cdn_url)

    result = subprocess.run(cmd)
    file_size = out_path.stat().st_size if out_path.exists() else 0
    if result.returncode != 0 or file_size < 1024 * 1024:  # 1MB 미만이면 실패로 간주
        out_path.unlink(missing_ok=True)
        print(f"\n다운로드 실패 (파일 크기: {file_size} bytes).")
        print("참고: CDN 403은 대개 Referer 누락 때문이고 이 스크립트는 이미 붙여 보낸다. 그래도 실패하면 쿠키가 필요한 강의다.")
        print("\n브라우저에서 다음 단계를 따라주세요:")
        print("1. 강의 페이지 열기 (로그인 상태)")
        print("2. F12 → Network 탭 → 영상 재생")
        print("3. commonscdn 또는 screen.mp4 요청 우클릭 → Copy as cURL")
        print(f"\n그 후 다시 실행: python3 ajou_downloader.py https://portfolio.ajou.ac.kr/em/{content_id} --cookies \"PHPSESSID=xxx; ...\"")
        sys.exit(1)

    print(f"\n저장됨: {out_path} ({out_path.stat().st_size / 1024 / 1024:.1f} MB)")
    return out_path


def summarize_with_gemini(video_path: Path, title: str, model_name: str = DEFAULT_MODEL) -> Path:
    if not GEMINI_API_KEY:
        print("GEMINI_API_KEY 또는 GOOGLE_API_KEY가 존재하지 않거나 올바르지 않습니다.")
        sys.exit(1)

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)

    print(f"Gemini에 영상 업로드 중... ({video_path.stat().st_size / 1024 / 1024:.1f} MB)")
    with open(video_path, "rb") as f:
        video_file = client.files.upload(
            file=f,
            config=types.UploadFileConfig(mime_type="video/mp4", display_name=title)
        )

    print("처리 대기 중...", end="", flush=True)
    while video_file.state.name == "PROCESSING":
        time.sleep(5)
        video_file = client.files.get(name=video_file.name)
        print(".", end="", flush=True)
    print()

    if video_file.state.name != "ACTIVE":
        print(f"업로드 실패: {video_file.state.name}")
        sys.exit(1)

    prompt = f"""당신은 대학교 강의 전문 필기 도우미입니다. 아래 강의 영상을 처음부터 끝까지 빠짐없이 분석하여 완전한 강의 노트를 작성해주세요.

강의 제목: {title}

## 작성 원칙
- 강의에서 교수가 설명한 내용을 최대한 상세하게 기록하세요
- 예시, 비유, 사례는 모두 포함하세요
- 판서 내용, 슬라이드 텍스트도 빠짐없이 기록하세요
- 강의 흐름을 끊지 말고 연속적으로 서술하세요
- 중요한 부분은 **굵게** 표시하세요
- 개념 간 비교, 분류, 대응 관계가 있으면 반드시 Markdown 표로 정리하세요
- 표가 적합한 경우: 용어 비교, 개념 분류, 특징 나열, 예시 대응, 장단점 비교 등

---

## 1. 강의 개요
(이 강의에서 다루는 핵심 주제와 학습 목표를 3~5문장으로 서술)

## 2. 핵심 용어 및 개념 정의
(강의에서 등장한 모든 개념/용어를 정의와 함께 정리. 비교 가능한 개념은 표로 작성)

예시 표 형식:
| 용어 | 정의 | 예시 |
|------|------|------|
| 개념A | 설명 | 예시 |

## 3. 강의 본문 (상세 필기)
(시간 순서대로 강의 내용을 소주제별로 구분하여 상세히 서술. 각 소주제마다 교수의 설명, 예시, 판서 내용을 빠짐없이 포함. 분류/나열 구조가 있으면 표 활용)

## 4. 예시 및 사례 모음
(강의에서 언급된 모든 예시와 사례를 원문에 가깝게 재현. 예시가 여러 개면 표로 정리)

## 5. 시험 대비 핵심 정리
(시험에 나올 가능성이 높은 개념, 정의, 비교 내용 정리. 비교 항목은 반드시 표로 작성)

## 6. 강의 요약
(전체 강의 내용을 논리적 흐름에 따라 500자 이상으로 서술 요약)
"""
    print("요약 생성 중...")
    response = client.models.generate_content(
        model=model_name,
        contents=[types.Part.from_uri(file_uri=video_file.uri, mime_type="video/mp4"), prompt]
    )

    summary_path = subject_dir(title) / f"{safe_filename(title)}_요약.md"
    summary_path.write_text(f"# {title} - 강의 요약\n\n{response.text}", encoding="utf-8")
    print(f"요약 저장됨: {summary_path}")

    client.files.delete(name=video_file.name)
    return summary_path


LOCAL_PY = Path.home() / ".local/share/lecture-stt/.venv/bin/python"
LOCAL_SCRIPT = Path.home() / ".local/share/lecture-stt/local_summarize.py"


def summarize_locally(video_path: Path, title: str, cli: str, model: str, slides: str):
    """API 비용 없이: mlx-whisper 받아쓰기 + 장면 캡처 → 로그인된 Claude Code(또는 agy)로 요약."""
    if not LOCAL_PY.exists() or not LOCAL_SCRIPT.exists():
        print(f"로컬 요약 환경이 없음: {LOCAL_SCRIPT}  (--engine gemini 로 대체 가능)")
        sys.exit(1)
    cmd = [str(LOCAL_PY), str(LOCAL_SCRIPT), str(video_path), "--title", title, "--engine", cli]
    if model:
        cmd += ["--model", model]
    if slides:
        cmd += ["--slides", slides]
    subprocess.run(cmd, check=True)


def main():
    parser = argparse.ArgumentParser(description="Ajou 강의 다운로드 + Gemini 요약")
    parser.add_argument("url", help="https://portfolio.ajou.ac.kr/em/<content_id>")
    parser.add_argument("--cookies", default="", help="브라우저 쿠키 문자열 (403 시 필요)")
    parser.add_argument("--no-summary", action="store_true", help="요약 생성 건너뜀")
    parser.add_argument("--delete-after", action="store_true", help="요약 후 영상 파일 삭제")
    parser.add_argument("--model", default="", help=f"요약 모델 (gemini 기본값: {DEFAULT_MODEL}, local 기본값: sonnet)")
    parser.add_argument("--engine", default="local", choices=["local", "gemini"],
                        help="local = 맥에서 받아쓰기 + Claude Code/agy 요약(무료, 기본값) · gemini = Gemini API(유료)")
    parser.add_argument("--local-cli", default="claude", choices=["claude", "agy", "agy-video"],
                        help="local 요약 방식: claude(받아쓰기+캡처→Claude Code) · agy(같은 자료→Antigravity) · agy-video(Gemini 구독이 영상 직접 시청)")
    parser.add_argument("--slides", default="", help="(local) 슬라이드 PDF — 용어 표기 보정용")
    parser.add_argument("--subject", default="", help="저장 폴더(과목명) 직접 지정 — 제목이 녹화 시각뿐인 강의용")
    args = parser.parse_args()
    global SUBJECT_OVERRIDE
    SUBJECT_OVERRIDE = safe_filename(args.subject)

    match = re.search(r"/em/([a-f0-9]+)", args.url)
    if not match:
        print("URL 형식이 잘못됨. 예: https://portfolio.ajou.ac.kr/em/643f50a8ad83e")
        sys.exit(1)

    content_id = match.group(1)
    print(f"content_id: {content_id}")

    root = fetch_content_xml(content_id)
    title, filename, cdn_url = parse_metadata(root)
    print(f"제목: {title}")
    print(f"CDN: {cdn_url}")

    video_path = download_video(content_id, filename, cdn_url, title, args.cookies)

    if not args.no_summary:
        if args.engine == "gemini":
            summarize_with_gemini(video_path, title, args.model or DEFAULT_MODEL)
        else:
            summarize_locally(video_path, title, args.local_cli, args.model, args.slides)
        if args.delete_after:
            video_path.unlink()
            print(f"영상 삭제됨: {video_path}")


if __name__ == "__main__":
    main()
