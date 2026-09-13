#!/usr/bin/env python3
"""
Ajou Portfolio Lecture Local Summarizer
로컬 파이프라인: 영상 → Whisper 전사 + PDF 슬라이드 → Gemma(LM Studio) 비교대조 요약

Usage:
  python ajou_local_summary.py <url> [--cookies "..."] [--whisper-model medium] [--delete-after]
"""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ICLOUD_DIR = (
    Path.home()
    / "Library/Mobile Documents/com~apple~CloudDocs/아주대/ajou_univ/ajou_lectures_summary"
)

PDF_SEARCH_DIRS = [
    Path.home() / "Desktop",
    Path.home() / "Documents",
    Path.home() / "Downloads",
    Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/아주대",
]

DOWNLOADS_LEGACY_DIR = Path.home() / "Downloads/ajou_lectures"

LMSTUDIO_URL = "http://localhost:1234/v1/chat/completions"
DEFAULT_GEMMA_MODEL = "lmstudio/google/gemma-4-26b-a4b-qat"
MAX_PDF_PAGES = 40  # Gemma context window consideration


# ── Ajou URL parsing (shared logic) ─────────────────────────────────────────

def fetch_content_xml(content_id: str) -> ET.Element:
    url = (
        f"https://portfolio.ajou.ac.kr/viewer/ssplayer/uniplayer_support/"
        f"content.php?content_id={content_id}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req) as resp:
        return ET.fromstring(resp.read())


def parse_metadata(root: ET.Element) -> tuple[str, str, str]:
    title_el = root.find(".//title")
    title = title_el.text.strip() if title_el is not None and title_el.text else "lecture"
    media_el = root.find(".//main_media")
    filename = media_el.text.strip() if media_el is not None and media_el.text else "screen.mp4"
    cdn_template = ""
    for uri_el in root.findall(".//media_uri"):
        if uri_el.get("method") == "progressive" and uri_el.get("target") == "all":
            cdn_template = (uri_el.text or "").strip()
            break
    cdn_url = cdn_template.replace("[MEDIA_FILE]", filename) if cdn_template else ""
    return title, filename, cdn_url


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()


def extract_subject(title: str) -> str:
    match = re.search(r'\s+\d+주차|\s+\d+강|\s+\d+차시', title)
    if match:
        return title[: match.start()].strip()
    return title.strip()


def subject_dir(title: str) -> Path:
    subject = extract_subject(title)
    path = ICLOUD_DIR / subject
    path.mkdir(parents=True, exist_ok=True)
    return path


# ── Video download ────────────────────────────────────────────────────────────

def download_video(content_id: str, filename: str, cdn_url: str, title: str,
                   cookies: str, out_dir: Path) -> Path:
    out_path = out_dir / f"{safe_filename(title)}.mp4"
    if out_path.exists():
        print(f"이미 존재함: {out_path}")
        return out_path

    print(f"다운로드 중: {cdn_url}")
    cmd = [
        "curl", "-L", "--progress-bar",
        "-H", f"Referer: https://portfolio.ajou.ac.kr/em/{content_id}",
        "-H", "User-Agent: Mozilla/5.0",
        "-o", str(out_path),
    ]
    if cookies:
        cmd += ["-b", cookies]
    cmd.append(cdn_url)

    subprocess.run(cmd)
    size = out_path.stat().st_size if out_path.exists() else 0
    if size < 1024 * 1024:
        out_path.unlink(missing_ok=True)
        print(f"다운로드 실패 (크기: {size} bytes). 쿠키가 필요합니다.")
        sys.exit(1)

    print(f"\n저장됨: {out_path} ({size / 1024 / 1024:.1f} MB)")
    return out_path


# ── Audio extraction + Groq Whisper transcription ────────────────────────────

def _get_groq_key() -> str:
    key = os.environ.get("GROQ_API_KEY", "")
    if key:
        return key
    env_path = Path("/Users/leekijung/Documents/git/SODA-agent/jobs/.env")
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == "GROQ_API_KEY":
                    return v.strip()
    return ""


def extract_audio(video_path: Path, work_dir: Path) -> Path:
    # Groq 제한 25MB → mp3로 압축
    audio_path = work_dir / "audio.mp3"
    print("오디오 추출 중 (mp3)...")
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(video_path),
         "-vn", "-ar", "16000", "-ac", "1", "-b:a", "32k", str(audio_path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=True,
    )
    size_mb = audio_path.stat().st_size / 1024 / 1024
    print(f"오디오 추출 완료 ({size_mb:.1f} MB)")
    return audio_path


def _transcribe_chunk_groq(chunk_path: Path, groq_key: str) -> str:
    result = subprocess.run(
        [
            "curl", "-s", "-X", "POST",
            "https://api.groq.com/openai/v1/audio/transcriptions",
            "-H", f"Authorization: Bearer {groq_key}",
            "-F", f"file=@{chunk_path}",
            "-F", "model=whisper-large-v3-turbo",
            "-F", "language=ko",
            "-F", "response_format=text",
        ],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"Groq 전사 실패: {result.stderr[:200]}")
    # response_format=text 이면 plain text 반환, json이면 파싱 필요
    out = result.stdout.strip()
    if out.startswith("{"):
        import json as _json
        return _json.loads(out).get("text", out)
    return out


def transcribe(audio_path: Path, work_dir: Path, model: str = "groq") -> str:
    groq_key = _get_groq_key()
    if not groq_key:
        print("GROQ_API_KEY 없음")
        sys.exit(1)

    size_mb = audio_path.stat().st_size / 1024 / 1024
    print(f"Groq Whisper 전사 중... ({size_mb:.1f} MB)", flush=True)

    # 25MB 초과 시 청크 분할
    if size_mb > 24:
        print("25MB 초과 — ffmpeg로 청크 분할")
        chunks_dir = work_dir / "chunks"
        chunks_dir.mkdir(exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(audio_path),
             "-f", "segment", "-segment_time", "600",  # 10분
             "-c", "copy", str(chunks_dir / "chunk_%02d.mp3")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=True,
        )
        chunks = sorted(chunks_dir.glob("chunk_*.mp3"))
        parts = []
        for i, chunk in enumerate(chunks):
            print(f"  청크 {i+1}/{len(chunks)} 전사 중...", flush=True)
            parts.append(_transcribe_chunk_groq(chunk, groq_key))
        text = "\n".join(parts)
    else:
        text = _transcribe_chunk_groq(audio_path, groq_key)

    print(f"전사 완료 ({len(text)} chars)")
    return text


# ── PDF matching ──────────────────────────────────────────────────────────────

def _score_pdf(pdf_path: Path, subject: str) -> int:
    name = pdf_path.stem.lower()
    subj = subject.lower()
    if subj == name:
        return 100
    if subj in name:
        return 80
    words = subj.split()
    overlap = sum(1 for w in words if w in name)
    return int(overlap / max(len(words), 1) * 60)


def find_pdf(subject: str) -> Path | None:
    candidates: list[tuple[int, Path]] = []
    for base in PDF_SEARCH_DIRS:
        if not base.exists():
            continue
        for pdf in base.rglob("*.pdf"):
            score = _score_pdf(pdf, subject)
            if score > 0:
                candidates.append((score, pdf))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    best_score, best_pdf = candidates[0]
    print(f"PDF 매칭: {best_pdf.name} (점수 {best_score})")
    return best_pdf


# ── PDF → images ─────────────────────────────────────────────────────────────

def pdf_to_images(pdf_path: Path, work_dir: Path, max_pages: int = MAX_PDF_PAGES) -> list[Path]:
    print(f"PDF 슬라이드 추출 중: {pdf_path.name}")
    out_prefix = work_dir / "slide"
    result = subprocess.run(
        ["pdftoppm", "-png", "-r", "120", "-l", str(max_pages), str(pdf_path), str(out_prefix)],
        capture_output=True,
    )
    if result.returncode != 0:
        print("pdftoppm 실패:", result.stderr.decode()[:200])
        return []
    images = sorted(work_dir.glob("slide-*.png"))
    print(f"슬라이드 {len(images)}장 추출 완료")
    return images


def encode_image(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode()


# ── Gemma summarization via LM Studio ────────────────────────────────────────

def summarize_with_gemma(title: str, transcript: str, images: list[Path],
                         model: str = DEFAULT_GEMMA_MODEL) -> str:
    subject = extract_subject(title)
    pdf_note = f"첨부된 {len(images)}장의 PDF 슬라이드" if images else "PDF 자료 없음"

    prompt_text = f"""당신은 대학교 강의 전문 필기 도우미입니다.

강의 제목: {title}
과목: {subject}

아래 두 가지 자료를 비교·대조하여 완전한 강의 노트를 작성하세요:
1. 음성 전사 (강의 녹취록)
2. {pdf_note}

## 작성 원칙
- 음성 전사와 슬라이드 내용을 통합해 하나의 일관된 노트로 작성
- 슬라이드에만 있는 내용(텍스트, 도표, 정의)은 ★ 표시
- 음성에서 슬라이드를 보충 설명한 부분은 상세히 기록
- 개념 비교/분류가 있으면 반드시 Markdown 표로 정리
- 중요 용어/개념은 **굵게** 표시

---

## 1. 강의 개요
## 2. 핵심 용어 및 개념 정의
(비교 가능한 개념은 표로)

| 용어 | 정의 | 예시 |
|------|------|------|

## 3. 강의 본문 (상세 필기)
(슬라이드 순서 기준, 음성 설명 통합)

## 4. 예시 및 사례 모음
## 5. 시험 대비 핵심 정리
## 6. 강의 요약 (500자 이상)

---

### 음성 전사 내용:
{transcript[:6000]}
{"...(이하 생략)" if len(transcript) > 6000 else ""}
"""

    content: list[dict] = [{"type": "text", "text": prompt_text}]
    for img in images[:MAX_PDF_PAGES]:
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{encode_image(img)}"},
        })

    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.3,
        "max_tokens": 8192,
    }).encode()

    print(f"Gemma 요약 생성 중 (모델: {model})...")
    req = urllib.request.Request(
        LMSTUDIO_URL, data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            result = json.loads(resp.read())
            return result["choices"][0]["message"]["content"]
    except Exception as e:
        print(f"Gemma 호출 실패: {e}")
        sys.exit(1)


# ── Legacy cleanup ────────────────────────────────────────────────────────────

def _cleanup_legacy(subject: str, safe_title: str):
    """Downloads/ajou_lectures 에 남아있는 구 요약/전사/영상 파일 정리."""
    legacy_dir = DOWNLOADS_LEGACY_DIR / subject
    if not legacy_dir.exists():
        return
    removed = []
    for path in legacy_dir.iterdir():
        if path.stem.startswith(safe_title):
            path.unlink()
            removed.append(path.name)
    if removed:
        print(f"레거시 파일 정리: {', '.join(removed)}")
        # 폴더가 비었으면 같이 제거
        if not any(legacy_dir.iterdir()):
            legacy_dir.rmdir()


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Ajou 강의 로컬 요약 (Whisper + Gemma)")
    parser.add_argument("url", help="https://portfolio.ajou.ac.kr/em/<content_id>")
    parser.add_argument("--cookies", default="", help="브라우저 쿠키 문자열 (403 시 필요)")
    parser.add_argument("--whisper-model", default="groq",
                        help="전사 백엔드 (기본값: groq)")
    parser.add_argument("--gemma-model", default=DEFAULT_GEMMA_MODEL,
                        help=f"LM Studio 모델 ID (기본값: {DEFAULT_GEMMA_MODEL})")
    parser.add_argument("--delete-after", action="store_true", help="요약 후 영상 삭제")
    parser.add_argument("--no-pdf", action="store_true", help="PDF 매칭 건너뜀")
    args = parser.parse_args()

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

    subject = extract_subject(title)

    with tempfile.TemporaryDirectory(prefix="ajou_local_") as tmp:
        work_dir = Path(tmp)

        # 1. 영상 다운로드
        video_path = download_video(content_id, filename, cdn_url, title, args.cookies, work_dir)

        # 2. 오디오 추출 + 전사
        audio_path = extract_audio(video_path, work_dir)
        transcript = transcribe(audio_path, work_dir, model=args.whisper_model)

        # 3. PDF 매칭 + 슬라이드 추출
        images: list[Path] = []
        if not args.no_pdf:
            pdf_path = find_pdf(subject)
            if pdf_path:
                images = pdf_to_images(pdf_path, work_dir)
            else:
                print(f"PDF 없음 — '{subject}' 관련 파일을 찾지 못했습니다. 음성만으로 요약합니다.")

        # 4. Gemma 요약
        summary = summarize_with_gemma(title, transcript, images, model=args.gemma_model)

        # 5. 저장
        out_dir = subject_dir(title)
        summary_path = out_dir / f"{safe_filename(title)}_요약_로컬.md"

        pdf_info = f"PDF: {pdf_path.name} ({len(images)}장)" if images else "PDF: 없음"
        header = (
            f"# {title} - 강의 노트 (로컬)\n\n"
            f"> Whisper({args.whisper_model}) + Gemma 로컬 생성  \n"
            f"> {pdf_info}\n\n---\n\n"
        )
        summary_path.write_text(header + summary, encoding="utf-8")
        print(f"요약 저장됨: {summary_path}")

        # 6. 전사 텍스트 임시 저장 후 제거
        transcript_path = out_dir / f"{safe_filename(title)}_전사.txt"
        transcript_path.write_text(transcript, encoding="utf-8")
        transcript_path.unlink()
        print("전사 파일 정리됨")

        # 7. Downloads 레거시 파일 정리 (이미 iCloud로 이동된 것)
        _cleanup_legacy(subject, safe_filename(title))

        if args.delete_after:
            print("임시 영상 자동 정리됨 (tempdir)")

    print("완료!")


if __name__ == "__main__":
    main()
