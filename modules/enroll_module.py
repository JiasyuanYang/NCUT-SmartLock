"""
註冊模組（嵌入主視窗版）
- FaceEnroller：每呼叫一次 step() 處理一張影格，引導 5 個角度 × 2 張
- 聲紋：逐句錄音（含音量檢查）、建立聲紋並計算一致性
- update_face_cache：只計算新使用者的人臉向量（ArcFace），不重算其他人
- rollback：取消註冊時刪除這位使用者的資料夾
"""
import os
import traceback
import threading
import time
import shutil
import cv2
import numpy as np
import soundfile as sf

# MediaPipe 只有註冊引導會用到，等到真的開始拍照才載入（開機快約 2 秒）
mp = python = vision = None


def _load_mediapipe():
    global mp, python, vision
    if mp is None:
        import mediapipe as _mp
        from mediapipe.tasks import python as _python
        from mediapipe.tasks.python import vision as _vision
        mp, python, vision = _mp, _python, _vision

try:
    from modules import face_module, voice_module
except ImportError:
    import face_module
    import voice_module

DATA_DIR = "data"
LANDMARK_MODEL = "face_landmarker.task"

# ========== 人臉參數 ==========
YAW_TH = 15            # 左右轉閾值（度）
PITCH_TH = 7           # 上下閾值（度）
STABLE_FRAMES = 6      # 維持幾幀才拍（防模糊）
SHOTS_PER_POSE = 2
MIN_FACE_RATIO = 0.15  # 臉寬至少佔畫面寬
MIN_BRIGHT = 45        # 臉部平均亮度下限

# 畫面為鏡像顯示：使用者往自己的左邊轉 = 往畫面左邊轉
FACE_POSES = [
    {"key": "front", "name": "正面", "guide": "請正對鏡頭",
     "match": lambda y, p: abs(y) < YAW_TH and abs(p) < PITCH_TH},
    {"key": "left", "name": "向左", "guide": "← 請把頭慢慢轉向左邊",
     "match": lambda y, p: y > YAW_TH},
    {"key": "right", "name": "向右", "guide": "請把頭慢慢轉向右邊 →",
     "match": lambda y, p: y < -YAW_TH},
    {"key": "up", "name": "抬頭", "guide": "↑ 請稍微抬頭",
     "match": lambda y, p: p < -PITCH_TH},
    {"key": "down", "name": "低頭", "guide": "↓ 請稍微低頭",
     "match": lambda y, p: p > PITCH_TH},
]

# ========== 聲紋參數 ==========
# 第 4、7、8 句和 Telegram 驗證時唸的格式一樣（句子＋4 位數字）
# 註冊錄音的內容跟驗證時相近，聲紋分數會比較高、比較穩；三組數字合起來 0～9 都有唸到
VOICE_SENTENCES = [
    "開門，我回來了",
    "我是本人，請幫我開門",
    "今天天氣很好，我要回家了",
    "我是本人，請幫我開門，3 8 1 5",
    "一二三四五，六七八九十",
    "早安，這是我的聲音",
    "我是本人，請幫我開門，0 6 2 9",
    "我是本人，請幫我開門，7 4 1 0",
]


def _is_code_sentence(index):
    s = VOICE_SENTENCES[index]
    return sum(c.isdigit() for c in s) >= 4
MIN_RMS = 0.005        # 平均音量下限（太小代表沒錄到）
MIN_SPEECH_SEC = 1.0   # 每句至少要偵測到的說話時間（秒）


# ========== 共用 ==========
def person_dir(person_id):
    return os.path.join(DATA_DIR, person_id)


def rollback(person_id):
    """取消註冊：刪除這位使用者的所有檔案"""
    if person_id:
        shutil.rmtree(person_dir(person_id), ignore_errors=True)


def _estimate_pose(lm, w, h):
    """幾何法估計 yaw / pitch（度）；yaw 正 = 鼻子往影像右側"""
    nose = np.array([lm[1].x * w, lm[1].y * h])
    le = np.array([lm[33].x * w, lm[33].y * h])
    re = np.array([lm[263].x * w, lm[263].y * h])
    chin = np.array([lm[152].x * w, lm[152].y * h])
    fore = np.array([lm[10].x * w, lm[10].y * h])
    eye_c = (le + re) / 2
    eye_d = np.linalg.norm(re - le)
    fh = chin[1] - fore[1]
    if eye_d < 1 or fh < 1:
        return None, None
    yaw = (nose[0] - eye_c[0]) / eye_d * 90
    pitch = (nose[1] - (fore[1] + chin[1]) / 2) / fh * 120
    return yaw, pitch


def _face_box(lm, w, h, margin=0.06):
    """用 478 個特徵點框出臉（低頭、側臉也框得到）"""
    xs = [p.x for p in lm]
    ys = [p.y for p in lm]
    left = int((min(xs) - margin) * w)
    right = int((max(xs) + margin) * w)
    top = int((min(ys) - margin) * h)
    bottom = int((max(ys) + margin) * h)
    return (max(0, top), min(w, right), min(h, bottom), max(0, left))


_preload_started = {"v": False}


def preload():
    """背景先準備好註冊要用的東西（開機載入完成後呼叫一次，之後再呼叫不會重做）：
    MediaPipe、臉部特徵點模型、攝影機名稱清單。全部在背景執行緒做，畫面不會卡"""
    if _preload_started["v"]:
        return
    _preload_started["v"] = True

    def work():
        try:
            t = time.time()
            _load_mediapipe()
            face_module.init_detector()
            warm_landmarker()
            face_module.list_cameras()
            print(f"[註冊] 人臉模型與攝影機清單預先準備 {time.time() - t:.1f} 秒")
        except Exception:
            traceback.print_exc()
            _preload_started["v"] = False      # 失敗了，下次再試
    threading.Thread(target=work, daemon=True).start()


_shared_lm = {"lm": None}
_lm_lock = threading.Lock()


def warm_landmarker():
    """建好 MediaPipe 臉部特徵點模型（開機後在背景建好，整個程式共用，不用每次註冊重建）。
    MediaPipe 還沒 import 完回傳 None"""
    with _lm_lock:
        return _warm_landmarker()


def _warm_landmarker():
    if _shared_lm["lm"] is None and mp is not None and os.path.exists(LANDMARK_MODEL):
        try:
            t = time.time()
            base = python.BaseOptions(model_asset_path=LANDMARK_MODEL)
            opt = vision.FaceLandmarkerOptions(base_options=base, num_faces=1)
            _shared_lm["lm"] = vision.FaceLandmarker.create_from_options(opt)
            print(f"[註冊] 臉部特徵點模型預先建立 {time.time() - t:.1f} 秒")
        except Exception:
            traceback.print_exc()
    return _shared_lm["lm"]


def release_landmarker():
    lm, _shared_lm["lm"] = _shared_lm["lm"], None
    if lm is not None:
        try:
            lm.close()
        except Exception:
            pass


def prewarm_camera(cam_index):
    """按指紋的同時，在背景把攝影機打開熱機"""
    face_module.preopen_index(cam_index)


# ========== 人臉：逐幀引導採集 ==========
class FaceEnroller:
    def __init__(self, person_id):
        self.person_id = person_id
        self.faces_dir = os.path.join(person_dir(person_id), "faces")
        os.makedirs(self.faces_dir, exist_ok=True)
        self.cap = None
        self.landmarker = None
        self.saved_files = []
        self._reset_state()

    @property
    def total(self):
        return len(FACE_POSES) * SHOTS_PER_POSE

    def _reset_state(self):
        self.pose_i = 0
        self.shots = 0
        self.hold = 0
        self.last_t = 0.0
        self.flash_until = 0.0

    def open(self, cam_index):
        """進人臉步驟時呼叫。特徵點模型和攝影機通常都已經在背景準備好，這裡只是接手"""
        if not os.path.exists(LANDMARK_MODEL):
            return False, f"找不到模型檔 {LANDMARK_MODEL}"
        _load_mediapipe()
        face_module.init_detector()
        self.landmarker = warm_landmarker()       # 輸入姓名時已經建好的（共用，頁面關閉才釋放）
        self.own_landmarker = self.landmarker is None
        if self.own_landmarker:
            base = python.BaseOptions(model_asset_path=LANDMARK_MODEL)
            opt = vision.FaceLandmarkerOptions(base_options=base, num_faces=1)
            self.landmarker = vision.FaceLandmarker.create_from_options(opt)
        self.cap = face_module.take_camera(cam_index)     # 指紋步驟時已經熱機好的
        if self.cap is None:
            face_module.close_camera()
            self.cap = cv2.VideoCapture(cam_index, cv2.CAP_DSHOW)
        else:
            print("[註冊] 使用已熱機的攝影機")
        if not self.cap.isOpened():
            self.close()
            return False, "攝影機開啟失敗（可能被其他程式佔用）"
        return True, ""

    def reset(self):
        """重新拍攝：刪掉這次拍的照片，從正面重來"""
        for p in self.saved_files:
            try:
                os.remove(p)
            except OSError:
                pass
        self.saved_files = []
        self._reset_state()

    def close(self):
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        if self.landmarker is not None:
            if getattr(self, "own_landmarker", True):
                self.landmarker.close()
            self.landmarker = None

    def _save(self, frame):
        n = len([f for f in os.listdir(self.faces_dir) if f.endswith(".jpg")]) + 1
        path = os.path.join(self.faces_dir, f"img_{n:02d}.jpg")
        while os.path.exists(path):
            n += 1
            path = os.path.join(self.faces_dir, f"img_{n:02d}.jpg")
        cv2.imwrite(path, frame)
        self.saved_files.append(path)

    def step(self):
        """讀一張影格並推進流程，回傳 (顯示用影像BGR, 狀態dict)"""
        if self.cap is None:
            return None, None
        ret, frame = self.cap.read()
        if not ret or frame is None:
            return None, None

        h, w = frame.shape[:2]
        msg = ""
        matched = False
        box = None

        if self.pose_i < len(FACE_POSES):
            pose = FACE_POSES[self.pose_i]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            try:
                res = self.landmarker.detect(img)
            except Exception:
                if self.own_landmarker:
                    raise
                # 背景建的共用模型在這台電腦不能用：改在這個執行緒自己建一個（保險用）
                traceback.print_exc()
                print("[註冊] 共用的特徵點模型無法使用，改用自己建立的")
                base = python.BaseOptions(model_asset_path=LANDMARK_MODEL)
                opt = vision.FaceLandmarkerOptions(base_options=base, num_faces=1)
                self.landmarker = vision.FaceLandmarker.create_from_options(opt)
                self.own_landmarker = True
                res = self.landmarker.detect(img)

            if res.face_landmarks:
                lm = res.face_landmarks[0]
                box = _face_box(lm, w, h)
                top, right, bottom, left = box
                yaw, pitch = _estimate_pose(lm, w, h)
                region = frame[top:bottom, left:right]

                if right - left < MIN_FACE_RATIO * w:
                    msg = "請靠近鏡頭一點"
                    self.hold = 0
                elif region.size and region.mean() < MIN_BRIGHT:
                    msg = "光線不足，請開燈或面向光源"
                    self.hold = 0
                elif yaw is not None and pose["match"](yaw, pitch):
                    matched = True
                    self.hold += 1
                    if self.hold >= STABLE_FRAMES and time.time() - self.last_t > 0.5:
                        emb, _, _ = face_module.embed_largest(frame)
                        if emb is not None:
                            self._save(frame)
                            self.shots += 1
                            self.last_t = time.time()
                            self.flash_until = time.time() + 0.25
                            self.hold = 0
                            if self.shots >= SHOTS_PER_POSE:
                                self.pose_i += 1
                                self.shots = 0
                        else:
                            msg = "角度太偏，請稍微回正一點"
                            self.hold = 0
                    elif self.hold > 0:
                        msg = "保持住…"
                else:
                    self.hold = 0
            else:
                self.hold = 0
                msg = "請將臉對準鏡頭"

        done = self.pose_i >= len(FACE_POSES)
        cur = FACE_POSES[min(self.pose_i, len(FACE_POSES) - 1)]
        state = {
            "pose_index": self.pose_i,
            "guide": "完成！" if done else cur["guide"],
            "matched": matched,
            "hold": min(self.hold / STABLE_FRAMES, 1.0),
            "msg": msg,
            "saved": len(self.saved_files),
            "total": self.total,
            "done": done,
        }

        # ---- 顯示：鏡像畫面 + 臉框 + 穩定環 ----
        disp = cv2.flip(frame, 1)
        if box is not None:
            top, right, bottom, left = box
            color = (0, 220, 0) if matched else (0, 200, 255)
            cv2.rectangle(disp, (w - right, top), (w - left, bottom), color, 2)
        cx, cy, r = w - 55, h - 55, 34
        cv2.circle(disp, (cx, cy), r, (90, 90, 90), 4)
        if state["hold"] > 0:
            cv2.ellipse(disp, (cx, cy), (r, r), 0, -90, -90 + int(360 * state["hold"]),
                        (0, 220, 0), 6)
        if time.time() < self.flash_until:
            overlay = disp.copy()
            cv2.rectangle(overlay, (0, 0), (w, h), (0, 255, 0), -1)
            disp = cv2.addWeighted(overlay, 0.25, disp, 0.75, 0)
        return disp, state


def update_face_cache(person_id, known):
    """只計算新使用者的人臉向量（ArcFace），並寫回快取。
    回傳 (新的 known, 有效照片數)。可在背景執行緒呼叫。"""
    return face_module.update_person(person_id, known)


# ========== 聲紋 ==========
def _voices_dir(person_id):
    d = os.path.join(person_dir(person_id), "voices")
    os.makedirs(d, exist_ok=True)
    return d


def record_clip(person_id, index, prefix="v"):
    """錄第 index 句（從 0 起算）。回傳 (成功, 訊息, 音量rms)
    prefix="n"：補錄／重錄時的暫存檔，確定完成才會正式採用（commit_voice）"""
    if _is_code_sentence(index):          # 句子＋數字比較長，中間停一下也不會被切掉
        audio = voice_module.record_audio(voice_module.CODE_RECORD_SECONDS,
                                          silence=voice_module.CODE_SILENCE)
    else:
        audio = voice_module.record_audio()
    if audio.size == 0:
        return False, "沒有錄到聲音，請檢查麥克風", 0.0
    rms = float(np.sqrt(np.mean(audio ** 2)))
    if rms < MIN_RMS:
        return False, "聲音太小或沒錄到，請靠近麥克風、用正常音量再唸一次", rms
    if voice_module.clip_ratio(audio) > voice_module.CLIP_RATIO_MAX:
        return False, "聲音太大（破音），請離麥克風遠一點，或把 Windows 麥克風音量調低", rms
    info = voice_module.analyze_quality(audio)
    if info["speech_sec"] < MIN_SPEECH_SEC:
        return False, "句子好像沒唸完整，請把整句唸完", rms
    if info["snr_db"] < voice_module.MIN_SNR_DB:
        return False, "環境太吵，請換安靜一點的地方或靠近麥克風再唸一次", rms
    path = os.path.join(_voices_dir(person_id), f"{prefix}_{index + 1:02d}.wav")
    sf.write(path, audio, voice_module.SAMPLE_RATE)
    voice_module.invalidate(person_id)
    return True, "", rms


def clear_temp_clips(person_id):
    """刪除補錄到一半的暫存檔（n_XX.wav），原本的聲紋不受影響"""
    vdir = os.path.join(person_dir(person_id), "voices")
    if os.path.isdir(vdir):
        for f in os.listdir(vdir):
            if f.startswith("n_") and f.lower().endswith(".wav"):
                os.remove(os.path.join(vdir, f))
    voice_module.invalidate(person_id)


def commit_voice(person_id, replace):
    """正式採用剛錄好的暫存檔。
    replace=False（補錄）：保留原本的錄音，新錄音另存成 x_時間_XX.wav，
                           比對時取最像的幾句，所以平常和感冒的聲音都認得
    replace=True（重錄）：舊錄音移到 backup 資料夾，新錄音取代成 v_XX.wav"""
    vdir = _voices_dir(person_id)
    new = sorted(f for f in os.listdir(vdir) if f.startswith("n_") and f.lower().endswith(".wav"))
    if not new:
        return 0
    stamp = time.strftime("%Y%m%d_%H%M%S")
    if replace:
        bak = os.path.join("backup", f"{person_id}_voices_{stamp}")
        os.makedirs(bak, exist_ok=True)
        for f in os.listdir(vdir):
            if f not in new:
                shutil.move(os.path.join(vdir, f), os.path.join(bak, f))
        for f in new:
            os.replace(os.path.join(vdir, f), os.path.join(vdir, "v" + f[1:]))
    else:
        for f in new:
            os.replace(os.path.join(vdir, f), os.path.join(vdir, f"x_{stamp}{f[1:]}"))
    voice_module.invalidate(person_id)
    return len(new)


def delete_clip(person_id, index, prefix="v"):
    path = os.path.join(_voices_dir(person_id), f"{prefix}_{index + 1:02d}.wav")
    if os.path.exists(path):
        os.remove(path)
    voice_module.invalidate(person_id)


def delete_all_clips(person_id):
    shutil.rmtree(os.path.join(person_dir(person_id), "voices"), ignore_errors=True)
    voice_module.invalidate(person_id)


def build_voiceprint(person_id):
    """用所有錄音建立聲紋。回傳 (成功, 訊息, 平均一致性, 最低一致性)
    一致性 = 每一句和平均聲紋的相似度，越接近 1 代表錄音品質越穩定
    （和驗證時用同一套處理：voice_module.sample_embeddings）"""
    voice_module.invalidate(person_id)
    names, embeds = voice_module.sample_embeddings(person_id)
    # 只看註冊錄音（auto 資料夾是自適應樣本，重新註冊時已清除）
    keep = [i for i, n in enumerate(names) if not n.startswith("auto")]
    embeds = embeds[keep]
    if len(embeds) < 3:
        return False, "有效錄音太少，請重新錄製", 0.0, 0.0

    mean = np.mean(embeds, axis=0)
    np.save(os.path.join(person_dir(person_id), "voiceprint.npy"), mean)
    unit = mean / np.linalg.norm(mean)
    sims = [float(np.dot(e, unit) / np.linalg.norm(e)) for e in embeds]
    return True, "", float(np.mean(sims)), float(np.min(sims))
