"""
下載新版模型（只要執行一次）：
  1. 人臉：InsightFace buffalo_l（SCRFD 偵測 + ArcFace R50 辨識），約 280MB
  2. 聲紋：SpeechBrain ECAPA-TDNN，約 80MB
下載完會放在 models 資料夾。
"""
import os
import sys
import time
import zipfile
import urllib.request

MODEL_DIR = "models"
BUFFALO_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
NEED = ["det_10g.onnx", "w600k_r50.onnx"]


def _progress(start):
    def hook(blocks, bsize, total):
        done = blocks * bsize
        if total > 0:
            pct = min(100, done * 100 / total)
            speed = done / max(time.time() - start, 0.1) / 1e6
            sys.stdout.write(f"\r  {pct:5.1f}%  {done / 1e6:6.1f}/{total / 1e6:.0f} MB  {speed:.1f} MB/s")
            sys.stdout.flush()
    return hook


def get_face_models():
    os.makedirs(MODEL_DIR, exist_ok=True)
    if all(os.path.exists(os.path.join(MODEL_DIR, f)) for f in NEED):
        print("✓ 人臉模型已存在，略過")
        return True
    zpath = os.path.join(MODEL_DIR, "buffalo_l.zip")
    print("下載人臉模型 buffalo_l.zip（約 280MB）…")
    try:
        urllib.request.urlretrieve(BUFFALO_URL, zpath, _progress(time.time()))
        print()
        with zipfile.ZipFile(zpath) as z:
            for name in z.namelist():
                base = os.path.basename(name)
                if base in NEED:
                    with z.open(name) as src, open(os.path.join(MODEL_DIR, base), "wb") as dst:
                        dst.write(src.read())
                    print(f"  ✓ {base}")
        os.remove(zpath)
        return True
    except Exception as e:
        print(f"\n✗ 下載失敗：{e}")
        print(f"  也可以用瀏覽器下載 {BUFFALO_URL}，解壓縮後把 {', '.join(NEED)} 放進 models 資料夾")
        return False


def get_voice_model():
    print("下載聲紋模型 ECAPA-TDNN（約 80MB，第一次比較久）…")
    try:
        from modules import voice_module
        if voice_module._load_ecapa():
            print("✓ ECAPA 模型就緒")
            return True
    except Exception as e:
        print(f"✗ {e}")
    print("  ECAPA 無法使用，系統會自動改用 Resemblyzer（可以先確認 speechbrain 有沒有安裝）")
    return False


def self_test():
    print("\n自我測試…")
    try:
        import numpy as np
        from modules import face_module
        t = time.time()
        face_module.init_detector()
        img = np.zeros((480, 640, 3), np.uint8)
        face_module.detect_faces(img, face_module.DET_SIZE_LIVE)
        print(f"✓ 人臉模型可以執行（載入 {time.time() - t:.1f} 秒）")
    except Exception as e:
        print(f"✗ 人臉模型：{e}")


if __name__ == "__main__":
    ok1 = get_face_models()
    ok2 = get_voice_model()
    self_test()
    print("\n完成！" if ok1 else "\n人臉模型未就緒，請依照上面的提示處理")
    print("下一步：執行 main_app.py（第一次開啟會用新模型重算所有人的人臉，約 10～30 秒）")
