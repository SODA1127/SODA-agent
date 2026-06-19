# Ajou Portfolio Lecture Downloader

## Trigger
When the user provides a URL matching `https://portfolio.ajou.ac.kr/em/<content_id>`.

## Workflow

### Step 1 — Extract content_id
Parse the URL: `https://portfolio.ajou.ac.kr/em/<content_id>`

### Step 2 — Fetch video metadata
Run:
```bash
curl -s "https://portfolio.ajou.ac.kr/viewer/ssplayer/uniplayer_support/content.php?content_id=<content_id>"
```
Parse the XML response:
- `<main_media>` → filename (e.g. `screen.mp4`)
- `<media_uri method="progressive" target="all">` → CDN base URL (replace `[MEDIA_FILE]` with filename)

Final video URL: `https://ajou.commonscdn.com/contents7/AJOU100001/<content_id>/contents/media_files/<filename>`

### Step 3 — Attempt download
```bash
curl -L \
  -H "Referer: https://portfolio.ajou.ac.kr/em/<content_id>" \
  -H "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36" \
  -o <filename> \
  "<video_url>"
```

### Step 4 — If 403 (auth required)
Ask the user:
> 403이 떴습니다. 브라우저에서 다음 단계를 따라주세요:
> 1. 강의 페이지(`portfolio.ajou.ac.kr/em/<content_id>`) 열기 (로그인 상태)
> 2. F12 → Network 탭 → 영상 재생
> 3. `commonscdn` 또는 `screen.mp4` 요청 찾기
> 4. 우클릭 → **Copy as cURL** → 여기에 붙여넣기

When user pastes the cURL command:
- Extract the `-b` cookie string
- Run the download with those cookies + correct output filename

## Output
- Save to current directory as the original filename (e.g. `screen.mp4`)
- Report file size and save path on success

## Notes
- content.php is often accessible without auth; CDN may require session cookies
- Cookie values expire; always use fresh cookies if 403 persists
