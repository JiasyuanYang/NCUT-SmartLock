"""
設定模組：儲存/讀取使用者選擇的裝置（攝影機、麥克風）
設定存成 config.json，下次開啟自動沿用
"""
import json
import os

CONFIG_FILE = "config.json"

DEFAULT_CONFIG = {
    "camera_index": None,      # None = 自動偵測
    "camera_name": "",
    "mic_index": None,
    "mic_name": "",
    "auto_lock_wifi": True,    # 開程式時找不到門鎖，自動把電腦切到門鎖 WiFi「SmartLock」
}


def load_config():
    """讀取設定，檔案不存在或壞掉就回預設值"""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            # 補上缺少的欄位
            for k, v in DEFAULT_CONFIG.items():
                cfg.setdefault(k, v)
            return cfg
        except Exception as e:
            print(f"設定檔讀取失敗，使用預設值：{e}")
    return DEFAULT_CONFIG.copy()


def save_config(cfg):
    """儲存設定"""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        print(f"設定檔儲存失敗：{e}")
        return False


def get(key, default=None):
    return load_config().get(key, default)


def set_value(key, value):
    cfg = load_config()
    cfg[key] = value
    return save_config(cfg)


if __name__ == "__main__":
    print("目前設定：", load_config())