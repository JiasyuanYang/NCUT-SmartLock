"""
WiFi 模組（Windows）：讓電腦一鍵連上門鎖自己的 WiFi「SmartLock」

原理：用 Windows 內建的 netsh 建立 WiFi 設定檔再連線，任何一台 Windows 電腦都能用，
不用手動輸入密碼。連上後 ESP32 固定在 192.168.4.1。

注意：
  1. 電腦連到 SmartLock 之後，網路要靠門鎖分享（門鎖要連上有網路的熱點，
     而且韌體用 Arduino ESP32 核心 3.x 編譯）。沒有網路時 Telegram 驗證碼送不出去。
  2. Windows 11 新版查詢「附近有哪些 WiFi」需要開啟「定位服務」，
     沒開時會查不到，但直接連線一樣可以用。
"""
import locale
import os
import subprocess
import tempfile
import time
from xml.sax.saxutils import escape

try:
    from modules import lock_module
except ImportError:
    import lock_module

LOCK_SSID = "SmartLock"        # 要和 smartlock_esp32.ino 的 AP_SSID 一樣
LOCK_PASS = "REPLACE_AP_PASS"     # 要和 smartlock_esp32.ino 的 AP_PASS 一樣
CONNECT_WAIT_SEC = 15

_LOCATION_HINT = ("Windows 需要開啟定位服務才能查詢附近的 WiFi："
                  "設定 → 隱私權與安全性 → 位置 → 開啟")


def supported():
    return os.name == "nt"


def _netsh(*args, timeout=10):
    """執行 netsh wlan ...，回傳 (exit code, 輸出文字)
    用字串組命令：路徑要用 filename="..." 這種 netsh 認得的引號寫法"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = "netsh wlan " + " ".join(args)
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)
    except Exception as e:
        return -1, str(e)
    return p.returncode, _decode((p.stdout or b"") + (p.stderr or b""))


def _decode(out):
    """netsh 的輸出編碼不固定（UTF-8 或 Big5／cp950，看終端機設定），依序試到解得開為止"""
    for enc in ("utf-8", "cp950", locale.getpreferredencoding(False) or "mbcs", "mbcs"):
        try:
            return out.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return out.decode("utf-8", errors="replace")


def _profile_path():
    """WiFi 設定檔暫存位置：路徑不能有空白或中文（netsh 會讀不到），
    Windows 使用者名稱是中文時，系統暫存資料夾就不能用"""
    for d in (os.getcwd(), os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public")),
              os.environ.get("SystemDrive", "C:") + "\\"):
        try:
            d.encode("ascii")
        except UnicodeEncodeError:
            continue
        if " " in d or not os.path.isdir(d):
            continue
        return os.path.join(d, "smartlock_wifi_profile.xml")
    return os.path.join(tempfile.gettempdir(), "smartlock_wifi_profile.xml")


def _needs_location(text):
    t = text.lower()
    return "location" in t or "定位" in text or "位置" in text


def visible_networks():
    """附近看得到的 WiFi 名稱；查不到（例如沒開定位）回傳 None"""
    if not supported():
        return None
    code, text = _netsh("show", "networks")
    if code != 0 or _needs_location(text):
        return None
    names = []
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        key = key.strip()
        if sep and key.startswith("SSID") and not key.startswith("BSSID"):
            names.append(val.strip())
    return names


def current_wifi():
    """這台電腦目前連的 WiFi：{"ssid": 名稱, "signal": 訊號%}；沒連 WiFi 回傳 None"""
    if not supported():
        return None
    code, text = _netsh("show", "interfaces")
    if code != 0:
        return None
    ssid, signal = None, None
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if not sep:
            continue
        if key == "SSID" and ssid is None:
            ssid = val
        elif key in ("Signal", "訊號", "信號", "信号") and signal is None:
            try:
                signal = int(val.rstrip("%").strip())
            except ValueError:
                pass
    if not ssid:
        return None
    return {"ssid": ssid, "signal": signal}


def internet_ok(host="api.telegram.org", timeout=2.5):
    """連得到 Telegram 嗎（驗證碼要靠它）"""
    import socket
    try:
        with socket.create_connection((host, 443), timeout=timeout):
            return True
    except OSError:
        return False


def lock_wifi_visible():
    """True / False；查不到時回傳 None（不確定）"""
    names = visible_networks()
    if names is None:
        return None
    return LOCK_SSID in names


def _profile_xml(ssid, password):
    s, p = escape(ssid), escape(password)
    return f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>{s}</name>
  <SSIDConfig><SSID><name>{s}</name></SSID></SSIDConfig>
  <connectionType>ESS</connectionType>
  <connectionMode>auto</connectionMode>
  <MSM><security>
    <authEncryption>
      <authentication>WPA2PSK</authentication>
      <encryption>AES</encryption>
      <useOneX>false</useOneX>
    </authEncryption>
    <sharedKey>
      <keyType>passPhrase</keyType>
      <protected>false</protected>
      <keyMaterial>{p}</keyMaterial>
    </sharedKey>
  </security></MSM>
</WLANProfile>
"""


def connect_lock_wifi(ssid=LOCK_SSID, password=LOCK_PASS, wait=CONNECT_WAIT_SEC):
    """讓這台電腦連到門鎖 WiFi。回傳 (成功, 訊息)。會花幾秒，請在背景執行緒呼叫。"""
    if not supported():
        return False, "自動連線只支援 Windows，請手動把電腦連到 WiFi「%s」" % ssid

    # 1. 建立（或更新）WiFi 設定檔，密碼直接寫進去
    path = _profile_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(_profile_xml(ssid, password))
        code, text = _netsh("add", "profile", f'filename="{path}"', "user=current")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    print(f"[WiFi] netsh add profile（{path}）→ {code}：{text.strip()}")
    if code != 0:
        return False, f"建立 WiFi 設定檔失敗：{text.strip()[:150]}"

    # 2. 連線
    code, text = _netsh("connect", f'name="{ssid}"', f'ssid="{ssid}"')
    print(f"[WiFi] netsh connect → {code}：{text.strip()}")
    if code != 0:
        msg = text.strip()[:120]
        if _needs_location(text):
            msg = _LOCATION_HINT
        return False, f"連不上「{ssid}」：{msg}\n（門鎖有沒有通電？離電腦太遠？）"

    # 3. 等 Windows 拿到 IP，確認真的找得到門鎖
    lock_module.forget()
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(1.0)
        lock_module.forget()
        ok, _ = lock_module.status()
        if ok:
            return True, f"電腦已連上「{ssid}」，找到門鎖（{lock_module.AP_IP}）"
    return False, (f"已要求連到「{ssid}」，但 {wait} 秒內找不到門鎖。\n"
                   f"請確認門鎖已燒錄新版韌體（v6），或手動在 Windows 的 WiFi 清單選「{ssid}」")


if __name__ == "__main__":
    print("附近的 WiFi：", visible_networks())
    print(connect_lock_wifi())
