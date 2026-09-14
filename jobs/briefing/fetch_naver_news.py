import json
import os
import urllib.request
import re
import html
import sys
import time

# ⚠️ 예전에 여기 이 두 줄이 있었다 (2026-09-14 제거):
#
#     import ssl
#     ssl._create_default_https_context = ssl._create_unverified_context
#
#   프로세스 전체의 TLS 인증서 검증을 껐다. 이 파일이 때리는 곳은
#   finance.naver.com · m.stock.naver.com · n.news.naver.com 셋 다 공개
#   서비스라 인증서가 멀쩡하다 (검증 켠 채로 HTTP 200 실측 확인).
#   다시 인증서 오류가 나면 검증을 끄지 말고 certifi 를 갱신할 것:
#       python3 -m pip install --upgrade certifi


def get_news_robust():
    try:
        # Use a more common User-Agent
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
        }
        
        # Try Naver Finance PC News Page (EUC-KR)
        url = "https://finance.naver.com/news/mainnews.naver"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as response:
            content = response.read().decode('euc-kr', errors='replace')
            
            # Extract links like: /news/news_read.naver?article_id=0005247712&office_id=015
            # And titles in the next tag
            pattern = r'<a href="(/news/news_read\.naver\?article_id=(\d+)&office_id=(\d+)[^"]+)"[^>]*>([^<]+)</a>'
            matches = re.findall(pattern, content)
            
            news_items = []
            for link, art_id, off_id, title in matches:
                title = title.strip()
                if title and len(title) > 5:
                    full_url = f"https://finance.naver.com{link}"
                    news_items.append({"title": html.unescape(title), "url": full_url})
            
            if news_items:
                # Remove duplicates based on title
                seen = set()
                unique_news = []
                for item in news_items:
                    if item["title"] not in seen:
                        seen.add(item["title"])
                        unique_news.append(item)
                return unique_news[:30] # Collect more initially for better selection

        # Try Mobile as fallback
        url = "https://m.stock.naver.com/investment/news/mainnews"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as response:
            content = response.read().decode('utf-8', errors='replace')
            # Look for article links in mobile format
            pattern = r'href="(https://n\.news\.naver\.com/article/[^"]+)".*?>(?:<[^>]+>)*([^<]+)'
            matches = re.findall(pattern, content)
            news_items = []
            for u, t in matches:
                t = t.strip()
                if t and len(t) > 5 and not t.startswith('http'):
                    news_items.append({"title": html.unescape(t), "url": u})
            
            if news_items:
                return news_items[:30]

    except Exception as e:
        # print(f"Scraping Error: {e}", file=sys.stderr)
        pass
    return None

def call_gemini(model, prompt, api_key):
    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        actual_model = model
        if model == 'gemini-pro':
            actual_model = 'gemini-1.5-pro'
        response = client.models.generate_content(
            model=actual_model,
            contents=prompt
        )
        if response.text:
            return response.text.strip()
    except Exception as e:
        pass
    return None

def clean_output(text):
    if not text: return ""
    lines = text.split('\n')
    cleaned_lines = []
    
    for line in lines:
        line = line.strip()
        if not line: continue
        
        # Skip conversational filler (e.g., "Here is the summary...")
        # If line doesn't start with a bullet or special char, and is not a title-like line, skip it
        # But allow if it looks like a list item starting with * or - or •
        if not re.match(r'^[\*•\-]', line):
            # Double check it's not a title
            continue

        # Remove markdown bolding ** **
        line = line.replace('**', '')
        
        # Normalize bullets: replace leading '*', '-', '• ', '•' with just '• '
        # Also fix double bullets like "* •" or "• •"
        line = re.sub(r'^[\*\-\•\s]+', '• ', line)
        
        cleaned_lines.append(line)
        
    return "\n".join(cleaned_lines)

def summarize_with_api(news_list):
    api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    
    # Prepare prompt with strict formatting instructions
    news_text = "\n".join([f"- {item['title']} (링크: {item['url']})" for item in news_list[:20]])
    prompt = f"""
다음은 네이버 금융 주요 뉴스입니다:
{news_text}

이 중에서 가장 중요한 시장 흐름이나 기업 이슈 10개를 선정하여 한 줄로 요약해주세요.

[필수 제약사항]
1. 서론, 인사말, '다음은 요약입니다' 같은 불필요한 문장은 절대 출력하지 마세요. 오직 목록만 출력하세요.
2. 각 라인은 반드시 '• ' (불릿+공백)으로 시작해야 합니다.
3. 마크다운 볼드체(**)를 사용하지 마세요.
4. 중복된 내용의 뉴스는 하나로 통합하세요.

형식:
• [제목] - [한줄요약] (링크)
"""

    result_text = None
    if api_key:
        # Try primary model (gemini-2.5-flash)
        res = call_gemini("gemini-2.5-flash", prompt, api_key)
        if res: 
            result_text = res
        else:
            # Try fallback model (gemini-2.5-pro)
            time.sleep(1)
            res = call_gemini("gemini-2.5-pro", prompt, api_key) 
            if res: result_text = res

    if result_text:
        return clean_output(result_text)

    # Fallback to raw list if API fails
    fallback_lines = ["⚠️ AI 요약 실패 (API 제한/오류), 주요 뉴스 원문입니다:\n"]
    for item in news_list[:10]:
        fallback_lines.append(f"• {item['title']} (링크: {item['url']})")
    
    return "\n".join(fallback_lines)

if __name__ == "__main__":
    news = get_news_robust()
    if news:
        print(summarize_with_api(news))
    else:
        print("실시간 뉴스를 가져오지 못했습니다. 네이버 금융에서 직접 확인해주세요. ⚠️")
