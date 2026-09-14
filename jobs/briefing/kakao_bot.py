import json
import os
import ssl
import sys
import time
import urllib.request
import urllib.parse
import urllib.error

# 카카오 앱 키들 (환경변수에서 로드)
JS_APP_KEY = os.environ.get("KAKAO_JS_APP_KEY", "")
REST_API_KEY = os.environ.get("KAKAO_REST_API_KEY", "")
REDIRECT_URI = "http://localhost:8000/callback"
TOKEN_FILE = os.path.expanduser("~/.kakao_tokens.json")

# 텔레그램 알림 (토큰 만료 경고용)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "7318576351")

def _ssl_ctx():
    """인증서를 제대로 검증하는 기본 컨텍스트.

    ⚠️ 예전엔 여기서 `check_hostname = False` + `verify_mode = CERT_NONE` 을
       걸어 뒀다. 주석은 "자체 서명 인증서 우회" 였는데, **이 파일은 자체 서명
       인증서를 쓰는 곳에 접속하지 않는다.** 상대는 kauth.kakao.com ·
       kapi.kakao.com · api.telegram.org 셋 다 공개 서비스다.

       그 상태로 이 모듈은 **카카오 OAuth 토큰과 텔레그램 봇 토큰을 실어
       보냈다.** 검증이 꺼져 있으면 중간자가 아무 인증서나 내밀어도 연결이
       맺어지므로, 자격증명을 그대로 건네주게 된다. 검증을 켠 채로 세 호스트
       모두 정상 통신되는 걸 확인하고 되돌렸다 (2026-09-14).

       인증서 오류가 나면 검증을 끄지 말고 certifi 를 갱신할 것:
           python3 -m pip install --upgrade certifi
    """
    return ssl.create_default_context()

def _urlopen(req, **kwargs):
    return urllib.request.urlopen(req, context=_ssl_ctx(), **kwargs)


def get_auth_url():
    """사용자 인증을 위한 URL 생성"""
    params = {
        "client_id": JS_APP_KEY,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "talk_message"
    }
    return f"https://kauth.kakao.com/oauth/authorize?{urllib.parse.urlencode(params)}"


def exchange_code_for_token(code):
    """인증 코드를 액세스 토큰으로 교환"""
    url = "https://kauth.kakao.com/oauth/token"
    params = {
        "grant_type": "authorization_code",
        "client_id": JS_APP_KEY,
        "redirect_uri": REDIRECT_URI,
        "code": code
    }
    data = urllib.parse.urlencode(params).encode()
    try:
        req = urllib.request.Request(url, data=data)
        with _urlopen(req) as response:
            tokens = json.loads(response.read().decode())
            save_tokens(tokens)
            print(f"✅ 토큰 저장 완료!")
            print(f"Access Token: {tokens.get('access_token')[:20]}...")
            return tokens
    except Exception as e:
        print(f"❌ 토큰 교환 실패: {e}")
        return None


def save_tokens(tokens):
    """토큰을 파일에 저장 (saved_at 타임스탬프 포함)"""
    tokens["saved_at"] = int(time.time())
    with open(TOKEN_FILE, "w") as f:
        json.dump(tokens, f)
    os.chmod(TOKEN_FILE, 0o600)


def load_tokens():
    """파일에서 토큰 로드"""
    if not os.path.exists(TOKEN_FILE):
        return None
    with open(TOKEN_FILE, "r") as f:
        return json.load(f)


def refresh_access_token():
    """리프레시 토큰으로 액세스 토큰 갱신"""
    tokens = load_tokens()
    if not tokens or "refresh_token" not in tokens:
        print("❌ 리프레시 토큰 없음")
        return None

    url = "https://kauth.kakao.com/oauth/token"
    params = {
        "grant_type": "refresh_token",
        "client_id": JS_APP_KEY,
        "refresh_token": tokens["refresh_token"]
    }
    data = urllib.parse.urlencode(params).encode()
    try:
        req = urllib.request.Request(url, data=data)
        with _urlopen(req) as response:
            new_tokens = json.loads(response.read().decode())
            tokens.update(new_tokens)
            save_tokens(tokens)
            print("✅ 액세스 토큰 갱신 완료")
            return tokens
    except Exception as e:
        print(f"❌ 토큰 갱신 실패: {e}")
        return None


def ensure_fresh_token():
    """
    발송 전 토큰 상태 확인 및 자동 갱신.
    - access_token 만료 30분 전이면 미리 갱신
    - refresh_token 만료 7일 전이면 텔레그램으로 재인증 알림
    반환값: True(정상), False(재인증 필요)
    """
    tokens = load_tokens()
    if not tokens:
        print("❌ 토큰 파일 없음. 재인증 필요")
        return False

    now = int(time.time())
    saved_at = tokens.get("saved_at", now)

    # access_token 만료 확인 (유효기간 2시간, 30분 전에 갱신)
    access_expires_in = tokens.get("expires_in", 7200)
    access_age = now - saved_at
    if access_age >= (access_expires_in - 1800):
        print("⚠️  액세스 토큰 만료 임박, 갱신 중...")
        tokens = refresh_access_token()
        if not tokens:
            _notify_telegram_reauth()
            return False

    # refresh_token 만료 확인 (보통 60일, 7일 전 경고)
    rt_expires_in = tokens.get("refresh_token_expires_in", 5184000)
    rt_age = now - saved_at
    days_left = (rt_expires_in - rt_age) / 86400
    if days_left < 7:
        msg = f"⚠️ [클로봇] 카카오 리프레시 토큰이 {days_left:.0f}일 후 만료됩니다!\n재인증이 필요합니다:\n{get_auth_url()}"
        print(msg)
        _notify_telegram(msg)

    return True


def _notify_telegram(text):
    """텔레그램으로 알림 전송"""
    if not TELEGRAM_BOT_TOKEN:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    params = {"chat_id": TELEGRAM_CHAT_ID, "text": text}
    data = urllib.parse.urlencode(params).encode()
    try:
        req = urllib.request.Request(url, data=data)
        with _urlopen(req):
            pass
    except Exception as e:
        print(f"텔레그램 알림 실패: {e}")


def _notify_telegram_reauth():
    """재인증 필요 알림"""
    msg = (
        "🚨 [클로봇] 카카오톡 토큰이 완전히 만료되었습니다!\n"
        f"아래 URL로 재인증 후 코드를 알려주세요:\n{get_auth_url()}"
    )
    print(msg)
    _notify_telegram(msg)


def send_to_memo(text, link_url="https://m.stock.naver.com/investment/news/flashnews"):
    """나에게 메모 메시지 보내기"""
    # 발송 전 토큰 상태 확인 및 자동 갱신
    if not ensure_fresh_token():
        return False

    tokens = load_tokens()
    if not tokens or "access_token" not in tokens:
        print("❌ Error: No access token found.")
        return False

    url = "https://kapi.kakao.com/v2/api/talk/memo/default/send"

    if not link_url.startswith("http"):
        link_url = "https://m.stock.naver.com/investment/news/flashnews"

    template = {
        "object_type": "text",
        "text": text,
        "link": {
            "web_url": link_url,
            "mobile_web_url": link_url
        },
        "button_title": "뉴스 원문 보기"
    }

    params = {"template_object": json.dumps(template)}
    data = urllib.parse.urlencode(params).encode()
    headers = {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Content-Type": "application/x-www-form-urlencoded"
    }

    try:
        req = urllib.request.Request(url, data=data, headers=headers)
        with _urlopen(req) as response:
            json.loads(response.read().decode())
            print("✅ 카카오톡 메모 발송 성공!")
            return True
    except urllib.error.HTTPError as e:
        error_body = e.read().decode()
        print(f"❌ HTTP Error: {e.code}, {error_body}")
        if e.code == 401:
            print("   액세스 토큰 만료. 강제 갱신 중...")
            if refresh_access_token():
                return send_to_memo(text, link_url)
            else:
                _notify_telegram_reauth()
        return False
    except Exception as e:
        print(f"❌ Error: {e}")
        return False


if __name__ == "__main__":
    # 텔레그램 토큰을 환경변수에서 읽기 (크론 환경 대응)
    if not TELEGRAM_BOT_TOKEN:
        # daily-economy-brief.sh 에서 export 된 값이 없으면 직접 읽기
        try:
            import subprocess
            result = subprocess.run(
                ["grep", "TELEGRAM_BOT_TOKEN", os.path.expanduser("~/clobot/scripts/daily-economy-brief.sh")],
                capture_output=True, text=True
            )
            for line in result.stdout.splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    val = line.split("=", 1)[1].strip().strip('"')
                    TELEGRAM_BOT_TOKEN = val
                    break
        except Exception:
            pass

    if len(sys.argv) < 2:
        print("Usage: python3 kakao_bot.py [auth_url | token <code> | send <text> [link_url] | check]")
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == "auth_url":
        print(f"🔗 인증 URL:\n{get_auth_url()}")
    elif cmd == "token":
        if len(sys.argv) < 3:
            print("Usage: python3 kakao_bot.py token <code>")
            sys.exit(1)
        exchange_code_for_token(sys.argv[2])
    elif cmd == "send":
        if len(sys.argv) < 3:
            print("Usage: python3 kakao_bot.py send <text> [link_url]")
            sys.exit(1)
        text = sys.argv[2]
        link = sys.argv[3] if len(sys.argv) > 3 else "https://m.stock.naver.com/investment/news/flashnews"
        success = send_to_memo(text, link)
        sys.exit(0 if success else 1)
    elif cmd == "check":
        # 토큰 상태만 확인 (알림 포함)
        ok = ensure_fresh_token()
        if ok:
            tokens = load_tokens()
            saved_at = tokens.get("saved_at", 0)
            rt_expires = tokens.get("refresh_token_expires_in", 5184000)
            days_left = (rt_expires - (int(time.time()) - saved_at)) / 86400
            print(f"✅ 토큰 정상 | 리프레시 토큰 잔여: {days_left:.0f}일")
        else:
            print("❌ 재인증 필요")
            sys.exit(1)
