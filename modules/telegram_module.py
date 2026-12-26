"""
Telegram 模組：一次性驗證碼（OTP）＋ 失敗通知

流程：
  指紋通過 → 產生 4 位隨機碼，送到「這位使用者」綁定的 Telegram
  聲音關 → 使用者唸「我是本人，請幫我開門」＋ 4 位數字（數字辨識＋聲紋同時比對）

安全設計：
  - 驗證碼只送給指紋辨識出來的那個人
  - 60 秒內有效、用過或失敗就作廢
  - 有綁定 Telegram 的人一定要驗證碼，送不出去（沒網路）就拒絕開鎖
  - 沒綁定的人用固定暗號「我是本人，請幫我開門」

設定：
  config.json 的 telegram_token（Bot Token，在系統設定輸入）
  telegram.json：{person_id: chat_id}（在使用者管理綁定）
"""
import json
import os
import random
import threading
import time

import requests

try:
    from modules import config_module, user_module
except ImportError:
    import config_module
    import user_module

API = "https://api.telegram.org/bot{token}/{method}"
BIND_FILE = "telegram.json"
CODE_DIGITS = 4
CODE_TTL_SEC = 60
TIMEOUT = 8

_lock = threading.Lock()
_update_offset = 0


# ========== 基本 ==========
def get_token():
    try:
        return (config_module.load_config().get("telegram_token") or "").strip()
    except Exception:
        return ""


def otp_required(pid):
    """這個人開鎖時要不要唸驗證碼：
    有設定 Token、開關打開、而且「這個人有綁定 Telegram」→ 一定要驗證碼（送不出去就拒絕）
    沒綁定的人 → 用固定暗號「我是本人，請幫我開門」"""
    return otp_enabled() and chat_of(pid) is not None


def otp_enabled():
    """有設定 Token 而且開關打開，才啟用驗證碼"""
    try:
        cfg = config_module.load_config()
    except Exception:
        return False
    return bool((cfg.get("telegram_token") or "").strip()) and cfg.get("telegram_otp", True)


def _call(method, token=None, files=None, timeout=TIMEOUT, **params):
    token = token or get_token()
    if not token:
        raise RuntimeError("尚未設定 Telegram Bot Token")
    url = API.format(token=token, method=method)
    if files:
        r = requests.post(url, data=params, files=files, timeout=timeout)
    else:
        r = requests.post(url, json=params, timeout=timeout)
    data = r.json()
    if not data.get("ok"):
        desc = data.get("description", f"HTTP {r.status_code}")
        if r.status_code == 401:
            desc = "Bot Token 錯誤"
        elif r.status_code == 403:
            desc = "對方封鎖了機器人，或還沒按過 Start"
        raise RuntimeError(desc)
    return data["result"]


def test_token(token):
    """回傳 (成功, 機器人名稱或錯誤訊息)"""
    try:
        me = _call("getMe", token=token.strip())
        return True, "@" + me.get("username", "")
    except requests.exceptions.RequestException:
        return False, "連不上 Telegram（電腦有沒有網路？）"
    except Exception as e:
        return False, str(e)


def send_message(chat_id, text):
    _call("sendMessage", chat_id=chat_id, text=text)


def send_photo(chat_id, jpg_bytes, caption=""):
    _call("sendPhoto", files={"photo": ("snapshot.jpg", jpg_bytes, "image/jpeg")},
          chat_id=str(chat_id), caption=caption, timeout=15)


# ========== 綁定 ==========
def load_bindings():
    if os.path.exists(BIND_FILE):
        try:
            with open(BIND_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_bindings(b):
    with open(BIND_FILE, "w", encoding="utf-8") as f:
        json.dump(b, f, ensure_ascii=False, indent=2)


def chat_of(pid):
    return load_bindings().get(pid)


def unbind(pid):
    b = load_bindings()
    b.pop(pid, None)
    _save_bindings(b)


def new_bind_code():
    return f"{random.randint(0, 999999):06d}"


def poll_bind(pid, code):
    """查看有沒有人傳了這組綁定碼給機器人。
    回傳 (狀態, 說明)：狀態 = "ok" / "wait" / "error" """
    global _update_offset
    try:
        with _lock:
            updates = _call("getUpdates", offset=_update_offset)   # Telegram 預設不等待，立即回傳
            for u in updates:
                _update_offset = max(_update_offset, u["update_id"] + 1)
                msg = u.get("message") or {}
                text = (msg.get("text") or "").replace("/start", "").strip()
                if text == code:
                    chat = msg["chat"]["id"]
                    who = msg.get("from", {}).get("first_name", "")
                    b = load_bindings()
                    b[pid] = chat
                    _save_bindings(b)
                    name = user_module.get_display_name(pid)
                    send_message(chat, f"✅ 綁定成功！\n之後「{name}」開鎖時，驗證碼會傳到這裡，"
                                       f"有人開鎖失敗也會通知你。")
                    return "ok", who
        return "wait", ""
    except requests.exceptions.RequestException:
        return "error", "連不上 Telegram（電腦有沒有網路？）"
    except Exception as e:
        return "error", str(e)


# ========== 一次性驗證碼 ==========
class OTP:
    """一次驗證流程的驗證碼。建立後在背景送出，用 state 查狀態：
    sending → sent / failed"""

    def __init__(self, pid):
        self.pid = pid
        self.code = "".join(random.choice("0123456789") for _ in range(CODE_DIGITS))
        self.state = "sending"
        self.error = ""
        self.sent_at = None
        self.used = False
        threading.Thread(target=self._send, daemon=True).start()

    def _send(self):
        chat = chat_of(self.pid)
        if chat is None:
            self.error = "這位使用者還沒綁定 Telegram（請到使用者管理綁定）"
            self.state = "failed"
            return
        try:
            spaced = " ".join(self.code)
            send_message(chat, f"🔐 開門驗證碼：{spaced}\n\n"
                               f"請對著麥克風唸：「我是本人，請幫我開門，{spaced}」\n"
                               f"{CODE_TTL_SEC} 秒內有效。如果不是你在開門，請注意！")
            self.sent_at = time.time()
            self.state = "sent"
            print(f"[Telegram] 驗證碼已送給 {self.pid}")
        except requests.exceptions.RequestException:
            self.error = "連不上 Telegram（電腦有沒有網路？）"
            self.state = "failed"
        except Exception as e:
            self.error = f"Telegram 傳送失敗：{e}"
            self.state = "failed"

    def expired(self):
        return self.sent_at is not None and time.time() - self.sent_at > CODE_TTL_SEC

    def valid(self):
        return self.state == "sent" and not self.used and not self.expired()


# ========== 失敗通知 ==========
def notify_failure(reason, streak, jpg_bytes=None, alarm=False):
    """在背景通知所有綁定的人"""
    if not get_token():
        return

    def work():
        text = (f"⚠️ 有人開鎖失敗\n原因：{reason}\n"
                f"時間：{time.strftime('%Y-%m-%d %H:%M:%S')}\n連續失敗：{streak} 次")
        if alarm:
            text += "\n🚨 已觸發蜂鳴器警報並暫停驗證"
        for pid, chat in load_bindings().items():
            try:
                if jpg_bytes:
                    send_photo(chat, jpg_bytes, text)
                else:
                    send_message(chat, text)
            except Exception as e:
                print(f"[Telegram] 失敗通知送不出去（{pid}）：{e}")
    threading.Thread(target=work, daemon=True).start()
