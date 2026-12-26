"""
指紋模組（電腦端）：透過 WiFi 呼叫 ESP32 上的 AS608
- 指紋模板存在 AS608 內部
- 電腦端只記錄「指紋編號 ↔ 使用者編號」對照（fingerprints.json）
- 一隻手指會登錄 3 個樣本（中央、偏上、偏側），3 個編號都對應同一位使用者
"""
import json
import os
import time
import requests

try:
    from modules import lock_module
except ImportError:
    import lock_module

MAP_FILE = "fingerprints.json"


# ========== 對照表 ==========
def load_map():
    if os.path.exists(MAP_FILE):
        try:
            with open(MAP_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"指紋對照表讀取失敗：{e}")
    return {}


def save_map(m):
    with open(MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)


def bind(finger_id, person_id):
    m = load_map()
    m[str(finger_id)] = person_id
    save_map(m)


def unbind(finger_id):
    m = load_map()
    m.pop(str(finger_id), None)
    save_map(m)


def person_of(finger_id):
    if finger_id is None:
        return None
    return load_map().get(str(finger_id))


def fingers_of(person_id):
    return sorted(int(k) for k, v in load_map().items() if v == person_id)


def next_free_id(exclude=()):
    used = {int(k) for k in load_map()} | set(exclude)
    n = 1
    while n in used:
        n += 1
    return n


# ========== ESP32 API ==========
def _api(path, **params):
    return lock_module._call(path, **params)


# WiFi 偶爾卡一下（門鎖在找熱點、手機熱點省電）不要馬上判定「連不到」，
# 連續失敗超過 OFFLINE_GRACE_SEC 秒才回報 offline，期間回傳 retry（畫面不動，下一輪再問）
OFFLINE_GRACE_SEC = 8.0
POLL_TIMEOUT = 2.0
_fail_since = {"t": None}


def _transient(err):
    now = time.time()
    if _fail_since["t"] is None:
        _fail_since["t"] = now
    if now - _fail_since["t"] < OFFLINE_GRACE_SEC:
        return True
    return False


def _ok():
    _fail_since["t"] = None


def info():
    """回傳 (成功, dict 或錯誤訊息)；dict 內有 count、capacity"""
    try:
        return True, _api("/finger/info")
    except requests.exceptions.HTTPError:
        return False, "ESP32 找不到指紋模組"
    except Exception as e:
        return False, f"連不到 ESP32：{e}"


SLOW_WARN_SEC = 1.0
_slow = {"n": 0}


def scan():
    """向 ESP32 拿指紋結果（ESP32 在背景持續掃描）。result：match / no_match / no_finger /
    lift（等手指移開）/ bad_image / read_error / search_error / busy / no_sensor / offline"""
    t = time.time()
    try:
        r = _api("/finger/scan", _timeout=POLL_TIMEOUT)
        _ok()
        return r
    except requests.exceptions.HTTPError:
        return {"result": "no_sensor"}
    except Exception as e:
        if _transient(e):
            return {"result": "retry", "error": str(e)}
        return {"result": "offline", "error": str(e)}
    finally:
        dt = time.time() - t
        if dt > SLOW_WARN_SEC:
            _slow["n"] += 1
            where = ("門鎖 WiFi 訊號不穩（離門鎖太遠，或門鎖正在找上網熱點）"
                     if lock_module.via() == "門鎖 WiFi" else "手機熱點訊號弱或省電中")
            print(f"[指紋] WiFi 回應慢：{dt:.1f} 秒（第 {_slow['n']} 次）——{where}")


def enroll_start(finger_id, dup=False):
    """開始登錄一個樣本（按兩次）。dup=True 時第一次按壓會檢查是否已被註冊。"""
    params = {"id": finger_id}
    if dup:
        params["dup"] = 1
    try:
        _api("/finger/enroll", **params)
        return True, ""
    except requests.exceptions.HTTPError:
        return False, "指紋模組未偵測到，或編號超出容量"
    except Exception as e:
        return False, f"連不到 ESP32：{e}"


def enroll_status():
    """state：lift / place1 / remove / place2 / done / error / idle / offline"""
    try:
        r = _api("/finger/enroll_status", _timeout=POLL_TIMEOUT)
        _ok()
        return r
    except Exception as e:
        if _transient(e):
            return {"state": "retry", "msg": str(e)}
        return {"state": "offline", "msg": str(e)}


def enroll_cancel():
    try:
        _api("/finger/cancel")
    except Exception:
        pass


def delete(finger_id):
    """從 AS608 刪除樣本並解除對照"""
    unbind(finger_id)
    try:
        return bool(_api("/finger/delete", id=finger_id).get("ok"))
    except Exception:
        return False


def delete_person(person_id):
    """刪除某位使用者的所有指紋樣本"""
    for fid in fingers_of(person_id):
        delete(fid)


if __name__ == "__main__":
    print("模組資訊：", info())
    print("對照表：", load_map())
    input("把手指放在感測器上，按 Enter 掃描...")
    print(scan())
