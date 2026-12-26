"""
開鎖模組：透過 WiFi 呼叫 ESP32 的 HTTP API
- 自動找 ESP32：門鎖 WiFi「SmartLock」(192.168.4.1) 或熱點上的 smartlock.local，找到就快取
- 使用 Session 重複使用連線
回傳格式維持 (成功與否, 訊息)
"""
import socket
import time
import threading
import ipaddress
import requests

try:
    from modules import config_module
except ImportError:
    import config_module

USE_HARDWARE = True
DEFAULT_HOST = "smartlock.local"
AP_IP = "192.168.4.1"         # 門鎖自己的 WiFi「SmartLock」：連上它，ESP32 永遠在這個位址
API_TOKEN = "REPLACE_API_TOKEN"
TIMEOUT = 3
PROBE_TIMEOUT_AP = (1.0, 2.0)   # 門鎖 WiFi：同一個網路、很快，等短一點
PROBE_TIMEOUT = (2.5, 3.0)      # 手機熱點：省電時比較慢，等久一點才不會誤判找不到
RETRY_AFTER = 3.0             # 找不到時，幾秒內不再重找（避免一直卡住畫面）

_session = requests.Session()
_cached_ip = None
_last_fail = 0.0
_find_lock = threading.Lock()


def _host_setting():
    return config_module.load_config().get("esp32_host") or ""


def _is_ip(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def _candidates():
    """要試的位址：設定檔指定的 → 門鎖 WiFi（192.168.4.1）→ 熱點上的 smartlock.local"""
    order = []
    host = _host_setting()
    if host:
        order.append(host)
    for h in (AP_IP, DEFAULT_HOST):
        if h not in order:
            order.append(h)
    return order


def _probe(host):
    """這個位址有沒有 ESP32？有就回傳 IP"""
    try:
        ip = host if _is_ip(host) else socket.gethostbyname(host)
        r = _session.get(f"http://{ip}/status", params={"token": API_TOKEN},
                         timeout=PROBE_TIMEOUT_AP if host == AP_IP else PROBE_TIMEOUT)
        if r.status_code == 200 and r.json().get("ok"):
            return ip
    except Exception:
        pass
    return None


def _resolve():
    """取得 ESP32 的 IP（找到後快取，之後不再查）"""
    global _cached_ip, _last_fail
    if _cached_ip:
        return _cached_ip
    with _find_lock:
        if _cached_ip:
            return _cached_ip
        if time.time() - _last_fail < RETRY_AFTER:
            raise requests.exceptions.ConnectionError(NOT_FOUND_MSG)
        t0 = time.time()
        for host in _candidates():
            ip = _probe(host)
            if ip:
                _cached_ip = ip
                print(f"[門鎖] 找到 ESP32：{host} → {ip}（{time.time() - t0:.2f} 秒）")
                return ip
        _last_fail = time.time()
        raise requests.exceptions.ConnectionError(NOT_FOUND_MSG)


NOT_FOUND_MSG = "找不到門鎖：請把電腦連到 WiFi「SmartLock」（密碼 REPLACE_AP_PASS）"


def forget():
    """WiFi 換了之後呼叫：清掉快取，下次重新找"""
    global _cached_ip, _last_fail
    _cached_ip = None
    _last_fail = 0.0


def via():
    """目前透過哪種方式連到門鎖"""
    if not _cached_ip:
        return ""
    return "門鎖 WiFi" if _cached_ip == AP_IP else "熱點"


def _call(path, _timeout=TIMEOUT, **params):
    """_timeout：這次請求最多等幾秒（指紋輪詢用短一點，卡住就下一輪再問）"""
    global _cached_ip
    params["token"] = API_TOKEN
    for attempt in range(2):
        try:
            ip = _resolve()
            r = _session.get(f"http://{ip}{path}", params=params, timeout=_timeout)
            r.raise_for_status()
            return r.json()
        except requests.exceptions.Timeout:
            raise                     # 逾時＝WiFi 卡一下，IP 沒錯，不要重新搜尋（重新搜尋會再多等好幾秒）
        except (requests.exceptions.ConnectionError, socket.gaierror):
            if _cached_ip is None or attempt == 1:
                raise                 # 根本沒找到就不用再試第二次
            _cached_ip = None         # 連線被拒／找不到：IP 可能變了、WiFi 換了，重找一次


def _safe_call(path, ok_msg, **params):
    if not USE_HARDWARE:
        return True, f"（模擬）{ok_msg}"
    t0 = time.time()
    try:
        _call(path, **params)
        ms = int((time.time() - t0) * 1000)
        return True, f"{ok_msg}（{ms} ms）"
    except requests.exceptions.Timeout:
        return False, "ESP32 無回應（逾時），請確認電源與 WiFi"
    except (requests.exceptions.ConnectionError, socket.gaierror):
        return False, NOT_FOUND_MSG
    except Exception as e:
        return False, f"開鎖裝置錯誤：{e}"


def unlock():
    return _safe_call("/unlock", "🔓 已開鎖")


def lock():
    return _safe_call("/lock", "🔒 已上鎖")


def alarm(times=3):
    return _safe_call("/beep", "已發出警示音", n=times)


def status():
    if not USE_HARDWARE:
        return True, "模擬模式"
    t0 = time.time()
    try:
        _call("/status")
        ms = int((time.time() - t0) * 1000)
        return True, f"ESP32 連線正常（{via()} {_cached_ip}，延遲 {ms} ms）"
    except (requests.exceptions.ConnectionError, socket.gaierror):
        return False, NOT_FOUND_MSG
    except requests.exceptions.Timeout:
        return False, "ESP32 無回應（逾時），請確認電源"
    except Exception as e:
        return False, f"ESP32 未連線：{e}"


if __name__ == "__main__":
    for i in range(3):
        print(unlock())
        time.sleep(4)