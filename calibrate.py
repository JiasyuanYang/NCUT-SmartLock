"""
人臉門檻校準
- 本人：data/test_self（不含註冊照）與 person_03 的註冊向量比 → 本人距離分布
- 陌生人：LFW 資料集每個人與 person_03 比 → 陌生人距離分布
- 掃描門檻，畫出 FAR / FRR 曲線，找最佳門檻
"""
import face_recognition
import numpy as np
import os
import matplotlib.pyplot as plt
from matplotlib import font_manager
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision
from sklearn.datasets import fetch_lfw_people

DATA_DIR = "data"
MODEL_PATH = "blaze_face_short_range.tflite"
ENROLLED_PERSON = "person_03"   # 你註冊的身份
TEST_SELF_DIR = "data/test_self"
LFW_MIN_FACES = 20              # LFW 只取樣本數夠的人，加速

# 讓 matplotlib 顯示中文
try:
    plt.rcParams['font.sans-serif'] = ['Microsoft JhengHei']
    plt.rcParams['axes.unicode_minus'] = False
except:
    pass

# ---------- MediaPipe 偵測器 ----------
base_opt = python.BaseOptions(model_asset_path=MODEL_PATH)
opt = vision.FaceDetectorOptions(base_options=base_opt, min_detection_confidence=0.4)
detector = vision.FaceDetector.create_from_options(opt)

def get_encoding(image):
    """給一張 RGB 圖，用 MediaPipe 找臉、dlib 算向量，回傳 128 維或 None"""
    h, w = image.shape[:2]
    mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=image)
    res = detector.detect(mp_img)
    if not res.detections:
        return None
    b = res.detections[0].bounding_box
    left, top = max(0, b.origin_x), max(0, b.origin_y)
    right, bottom = min(w, b.origin_x + b.width), min(h, b.origin_y + b.height)
    encs = face_recognition.face_encodings(image, [(top, right, bottom, left)])
    return encs[0] if encs else None

# ---------- ① 建立本人的「註冊向量」（平均）----------
print("=== 建立註冊向量 ===")
enroll_dir = os.path.join(DATA_DIR, ENROLLED_PERSON, "faces")
enroll_encs = []
for f in os.listdir(enroll_dir):
    if not f.lower().endswith(('.jpg', '.jpeg', '.png')):
        continue
    img = face_recognition.load_image_file(os.path.join(enroll_dir, f))
    e = get_encoding(img)
    if e is not None:
        enroll_encs.append(e)
enroll_vector = np.mean(enroll_encs, axis=0)
print(f"{ENROLLED_PERSON} 註冊向量完成（用了 {len(enroll_encs)} 張）")

# ---------- ② 本人測試照 → 本人距離分布 ----------
print("\n=== 計算本人距離（FRR 用）===")
self_distances = []
for f in os.listdir(TEST_SELF_DIR):
    if not f.lower().endswith(('.jpg', '.jpeg', '.png')):
        continue
    img = face_recognition.load_image_file(os.path.join(TEST_SELF_DIR, f))
    e = get_encoding(img)
    if e is not None:
        d = np.linalg.norm(enroll_vector - e)
        self_distances.append(d)
self_distances = np.array(self_distances)
print(f"本人測試照 {len(self_distances)} 張，距離：平均 {self_distances.mean():.3f}、最大 {self_distances.max():.3f}")

# ---------- ③ LFW 陌生人 → 陌生人距離分布 ----------
print("\n=== 下載並計算 LFW 陌生人距離（FAR 用，首次較慢）===")
lfw = fetch_lfw_people(min_faces_per_person=LFW_MIN_FACES, color=True, resize=1.0)
stranger_distances = []
n = len(lfw.images)
print(f"LFW 載入 {n} 張人臉，開始比對...")
for i, img_float in enumerate(lfw.images):
    img = (img_float * 255).astype(np.uint8)  # 轉成 0-255
    e = get_encoding(img)
    if e is not None:
        d = np.linalg.norm(enroll_vector - e)
        stranger_distances.append(d)
    if (i + 1) % 200 == 0:
        print(f"  已處理 {i+1}/{n}")
stranger_distances = np.array(stranger_distances)
print(f"陌生人 {len(stranger_distances)} 張，距離：平均 {stranger_distances.mean():.3f}、最小 {stranger_distances.min():.3f}")

# ---------- ④ 掃描門檻，算 FAR / FRR ----------
print("\n=== 掃描門檻 ===")
thresholds = np.arange(0.30, 0.75, 0.01)
frr_list, far_list = [], []
for t in thresholds:
    frr = np.mean(self_distances > t)        # 本人距離>門檻 = 被誤拒
    far = np.mean(stranger_distances < t)    # 陌生人距離<門檻 = 被誤放
    frr_list.append(frr)
    far_list.append(far)
frr_list, far_list = np.array(frr_list), np.array(far_list)

# 找 FAR 和 FRR 最接近的點（EER，等錯誤率）
eer_idx = np.argmin(np.abs(far_list - frr_list))
eer_threshold = thresholds[eer_idx]

# ---------- ⑤ 畫圖 ----------
plt.figure(figsize=(10, 6))
plt.plot(thresholds, far_list * 100, 'r-o', label='FAR 誤接受率（陌生人混入）', markersize=3)
plt.plot(thresholds, frr_list * 100, 'b-o', label='FRR 誤拒絕率（本人被擋）', markersize=3)
plt.axvline(eer_threshold, color='green', linestyle='--',
            label=f'建議門檻 = {eer_threshold:.2f}')
plt.xlabel('門檻值')
plt.ylabel('錯誤率 (%)')
plt.title('人臉辨識門檻校準 - FAR / FRR 曲線')
plt.legend()
plt.grid(True, alpha=0.3)
plt.savefig('calibration_result.png', dpi=150, bbox_inches='tight')
print(f"\n圖已存成 calibration_result.png")

# ---------- ⑥ 結論 ----------
print("\n========== 校準結論 ==========")
print(f"建議門檻（等錯誤率點）：{eer_threshold:.2f}")
print(f"在此門檻下：")
print(f"  FRR（本人被誤拒）：{frr_list[eer_idx]*100:.1f}%")
print(f"  FAR（陌生人誤入）：{far_list[eer_idx]*100:.1f}%")
print(f"\n本人距離：{self_distances.min():.3f} ~ {self_distances.max():.3f}")
print(f"陌生人距離：{stranger_distances.min():.3f} ~ {stranger_distances.max():.3f}")

detector.close()