# Ajou Portfolio Lecture Downloader

## Trigger
When the user provides a URL matching `https://portfolio.ajou.ac.kr/em/<content_id>`.

## Workflow

### Step 1 — Run the downloader script
```bash
python /Users/leekijung/Documents/git/SODA-agent/tools/ajou_downloader.py <url>
```

This will:
1. Fetch lecture metadata (title, filename) from content.php
2. Download MP4 to `~/Downloads/ajou_lectures/<title>.mp4`
3. Upload to Gemini and generate summary
4. Save summary to `~/Downloads/ajou_lectures/<title>_요약.md`

### Step 2 — If 403 (auth required)
Ask the user:
> 403이 떴습니다. 브라우저에서 다음 단계를 따라주세요:
> 1. 강의 페이지 열기 (로그인 상태)
> 2. F12 → Network 탭 → 영상 재생
> 3. `commonscdn` 또는 `screen.mp4` 요청 우클릭 → **Copy as cURL**
> 4. 여기에 붙여넣기

When user pastes cURL, extract the cookie string and run:
```bash
python ajou_downloader.py <url> --cookies "PHPSESSID=xxx; ..."
```

### Step 3 — 요약 후 영상 삭제
사용자가 "영상 제거", "영상 삭제", "요약만 남겨줘" 등의 말을 함께 하면 `--delete-after` 추가:
```bash
python3 ajou_downloader.py <url> --delete-after
python3 ajou_downloader.py <url> --cookies "..." --delete-after
```
요약 MD 파일은 유지되고 MP4만 삭제됨.

### Step 4 — 다운로드만 (요약 없이)
```bash
python3 ajou_downloader.py <url> --no-summary
```

## Output
저장 경로: `~/Library/Mobile Documents/com~apple~CloudDocs/아주대/ajou_univ/ajou_lectures_summary/<과목명>/`
- `<title>.mp4` — 강의 영상 (--delete-after 시 삭제)
- `<title>_요약.md` — Gemini 요약 (gemini-2.5-pro)

과목명은 제목에서 자동 추출 ("언어란 무엇인가 10주차 3강" → "언어란 무엇인가" 폴더)

## Notes
- `GOOGLE_API_KEY` is read from environment (`~/.zshrc`)
- Cookie values expire; use fresh cookies if 403 persists
- Gemini file upload may take a few minutes for long videos
