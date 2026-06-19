#!/bin/bash

# UTF-8 인코딩 설정
export LANG=ko_KR.UTF-8
export LC_ALL=ko_KR.UTF-8
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# API Key 설정 (크론 환경 대응)
export GOOGLE_API_KEY="${GOOGLE_API_KEY}"
export GEMINI_API_KEY="${GEMINI_API_KEY:-$GOOGLE_API_KEY}"
export NOTION_API_KEY="${NOTION_API_KEY}"

# 경로 설정
WORKSPACE_DIR="/Users/leekijung/clobot"
SCRIPTS_DIR="$WORKSPACE_DIR/scripts"
LOG_FILE="$WORKSPACE_DIR/memory/economy-brief.log"
DATE=$(date +"%Y-%m-%d %H:%M:%S")
BRIEF_DATE=$(date +"%m/%d")
DAY_OF_WEEK=$(date +"%A")

echo "[$DATE] 브리핑 작업 시작" >> "$LOG_FILE"

case "$DAY_OF_WEEK" in
    Monday) K_DAY="월요일" ;;
    Tuesday) K_DAY="화요일" ;;
    Wednesday) K_DAY="수요일" ;;
    Thursday) K_DAY="목요일" ;;
    Friday) K_DAY="금요일" ;;
    Saturday) K_DAY="토요일" ;;
    Sunday) K_DAY="일요일" ;;
    *) K_DAY="$DAY_OF_WEEK" ;;
esac

TELEGRAM_BOT_TOKEN="${TELEGRAM_BOT_TOKEN}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID}"

echo "[*] 시장 지수 데이터 수집 중..." >> "$LOG_FILE"

# 간단한 Python 스크립트로 지수 가져오기 (이모지 포함)
python3 << 'PYTHON_EOF' > /tmp/market_data.txt
import urllib.request
import json
import sys

def get_market_data(symbol, name):
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=1d"
        headers = {"User-Agent": "Mozilla/5.0"}
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.loads(response.read().decode())
            meta = data['chart']['result'][0]['meta']
            price = meta.get('regularMarketPrice')
            prev = meta.get('chartPreviousClose') or meta.get('previousClose')
            
            if price is not None and prev is not None:
                diff = price - prev
                pct = (diff / prev * 100) if prev != 0 else 0
                
                # 등락에 따른 이모지 추가
                if diff >= 0:
                    emoji = "📈"
                    sign = '+'
                else:
                    emoji = "📉"
                    sign = ''
                
                return f'• {emoji} {name}: {price:,.2f} ({sign}{pct:.2f}%)'
            else:
                return f'• {name}: N/A'
    except Exception as e:
        return f'• {name}: 데이터 수집 중'

indices = [
    ("^IXIC", "나스닥"),
    ("^GSPC", "S&P 500"),
    ("^DJI", "다우존스"),
    ("^NYA", "NYSE"),
    ("^N225", "닛케이225"),
    ("^KS11", "코스피"),
    ("^KQ11", "코스닥")
]

for symbol, name in indices:
    print(get_market_data(symbol, name))
PYTHON_EOF

INDICES_TEXT=$(cat /tmp/market_data.txt)

echo "[*] 네이버 금융 주요 뉴스 수집 및 요약 중..." >> "$LOG_FILE"
cd "$SCRIPTS_DIR"
# fetch_naver_news.py (updated to use GEMINI_API_KEY env var)
KOREA_NEWS=$(python3 fetch_naver_news.py)

if [ -z "$KOREA_NEWS" ] || [ "$KOREA_NEWS" == "수집 실패" ]; then
    echo "[!] 뉴스 수집 실패, 기본 메시지로 대체" >> "$LOG_FILE"
    KOREA_NEWS="실시간 뉴스를 가져오지 못했습니다. 네이버 금융에서 직접 확인해주세요. ⚠️"
fi

# 뉴스에서 링크 제거 (카카오톡용) - Regex improved to catch (링크: URL) and (URL)
# Handles cases like:
# "Summary (링크: https://...)"
# "Summary (https://...)"
# Also handles leading "Next news..." lines if any
KOREA_NEWS_NO_LINK=$(echo "$KOREA_NEWS" | sed -E 's/ \(링크:.*\)//g' | sed -E 's/ \(https?:\/\/.*\)//g')

# 이메일/텔레그램 전체 콘텐츠
CONTENT=$(cat << EOF
📊 경제 트렌드 종합 브리핑 - $BRIEF_DATE ($K_DAY)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

【 📈 주요 시장 지수 】
$INDICES_TEXT

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

【 🇰🇷 실시간 금융 주요 뉴스 요약 】

$KOREA_NEWS

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

✅ 이 브리핑은 클로봇 에이전트에 의해 자동 생성되었습니다.
EOF
)

# 카카오톡용 콘텐츠
KAKAO_CONTENT=$(cat << EOF
📊 경제 트렌드 브리핑 - $BRIEF_DATE ($K_DAY)
━━━━━━━━━━━━━━━
【 📈 시장 지수 】
$INDICES_TEXT
━━━━━━━━━━━━━━━
【 🇰🇷 주요 뉴스 】
$KOREA_NEWS_NO_LINK
EOF
)

echo "[*] 모든 채널 발송 시작" >> "$LOG_FILE"

# 이메일 발송
GMAIL_TMP=$(mktemp)
GMAIL_LOG=$(mktemp)
echo "$CONTENT" > /tmp/economy-brief-body.txt
/opt/homebrew/bin/gog gmail send --to dlrlwjd1127@gmail.com --subject "📊 경제 트렌드 종합 브리핑 - $BRIEF_DATE" --body-file /tmp/economy-brief-body.txt --account dlrlwjd1127@gmail.com > "$GMAIL_LOG" 2>&1
GMAIL_STATUS=$?
if [ $GMAIL_STATUS -eq 0 ]; then
  echo "✅ Gmail send OK" >> "$LOG_FILE"
  cat "$GMAIL_LOG" >> "$LOG_FILE"
else
  echo "❌ Gmail send failed (exit $GMAIL_STATUS)" >> "$LOG_FILE"
  cat "$GMAIL_LOG" >> "$LOG_FILE"
  if grep -qiE "invalid_grant|expired|401|authentication_error" "$GMAIL_LOG"; then
    echo "[*] Gmail auth status" >> "$LOG_FILE"
    /opt/homebrew/bin/gog auth status --account dlrlwjd1127@gmail.com >> "$LOG_FILE" 2>&1
  fi
fi

# 텔레그램 발송
curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
  --data "chat_id=${TELEGRAM_CHAT_ID}" \
  --data-urlencode "text=${CONTENT}" >> "$LOG_FILE" 2>&1

# 카카오톡 발송
python3 kakao_bot.py send "$KAKAO_CONTENT" "https://m.stock.naver.com/investment/news/mainnews" >> "$LOG_FILE" 2>&1

rm -f /tmp/economy-brief-body.txt /tmp/market_data.txt "$GMAIL_LOG" "$GMAIL_TMP"
echo "[✓] 모든 발송 완료! ($BRIEF_DATE)" >> "$LOG_FILE"
