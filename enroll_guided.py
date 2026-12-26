"""
引導式人臉註冊 v2 - Face ID 風格（中文、穩定擷取、每姿勢2張）
偵測姿態：MediaPipe Face Mesh  |  擷取向量：dlib（用臉部特徵點框，不用 HOG）
"""
import face_recognition
import numpy as np
import cv2
import os
import time
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision
from PIL import ImageFont, ImageDraw, Image

DATA_DIR = "data"
LANDMARK_MODEL = "face_landmarker.task"

YAW_TH = 15          # 左右轉閾值（度）
PITCH_TH = 7         # 上下閾值（度）— 已調小，低頭更靈敏
STABLE_FRAMES = 8    # 需維持穩定幾幀才擷取（防手震）
SHOTS_PER_POSE = 2   # 每個姿勢拍幾張
MIN_FACE_RATIO = 0.15  # 臉寬至少佔畫面寬的比例（太遠不拍）
MIN_BRIGHT = 45      # 臉部平均亮度下限（太暗不拍）

# ---------- 中文字繪製 ----------
_FONT_CACHE = {}
def get_font(size):
    if size not in _FONT_CACHE:
        try:
            _FONT_CACHE[size] = ImageFont.truetype("C:/Windows/Fonts/msjh.ttc", size)
        except:
            _FONT_CACHE[size] = ImageFont.load_default()
    return _FONT_CACHE[size]

def put_cn(img, text, pos, color, size=30, bg=None):
    img_pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(img_pil)
    font = get_font(size)
    if bg is not None:
        bbox = draw.textbbox(pos, text, font=font)
        draw.rectangle([bbox[0]-8, bbox[1]-4, bbox[2]+8, bbox[3]+4], fill=bg[::-1])
    draw.text(pos, text, font=font, fill=color[::-1])
    return cv2.cvtColor(np.array(img_pil), cv2.COLOR_RGB2BGR)

def choose_camera():
    print("\n正在偵測可用的攝影機...")
    available = []
    for i in range(5):
        cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
        if cap.isOpened():
            ret, _ = cap.read()
            if ret:
                available.append(i)
                print(f"  攝影機 {i}：可用")
            cap.release()
    if not available:
        return None
    if len(available) == 1:
        return available[0]
    while True:
        try:
            c = int(input(f"請輸入攝影機編號 {available}："))
            if c in available:
                return c
        except ValueError:
            pass

def estimate_pose(lm, w, h):
    """幾何法估計 yaw(正=右轉) / pitch(正=低頭)"""
    nose = np.array([lm[1].x*w, lm[1].y*h])
    le = np.array([lm[33].x*w, lm[33].y*h])
    re = np.array([lm[263].x*w, lm[263].y*h])
    chin = np.array([lm[152].x*w, lm[152].y*h])
    fore = np.array([lm[10].x*w, lm[10].y*h])
    eye_c = (le+re)/2
    eye_d = np.linalg.norm(re-le)
    fh = chin[1]-fore[1]
    if eye_d < 1 or fh < 1:
        return None, None
    yaw = (nose[0]-eye_c[0])/eye_d*90
    pitch = (nose[1]-(fore[1]+chin[1])/2)/fh*120
    return yaw, pitch

def face_box(lm, w, h, margin=0.06):
    xs = [p.x for p in lm]; ys = [p.y for p in lm]
    left = int((min(xs)-margin)*w); right = int((max(xs)+margin)*w)
    top = int((min(ys)-margin)*h); bottom = int((max(ys)+margin)*h)
    return (max(0,top), min(w,right), min(h,bottom), max(0,left))

# ---------- 5 個目標姿勢（十字）----------
# match: 傳入 yaw,pitch 判斷是否符合此姿勢（放寬：左右只看yaw，上下只看pitch）
POSES = [
    {"id":"front", "name":"正面", "guide":"請正對鏡頭",
     "match": lambda y,p: abs(y)<YAW_TH and abs(p)<PITCH_TH},
    {"id":"left",  "name":"左轉", "guide":"請向左轉頭",
     "match": lambda y,p: y < -YAW_TH},
    {"id":"right", "name":"右轉", "guide":"請向右轉頭",
     "match": lambda y,p: y > YAW_TH},
    {"id":"up",    "name":"抬頭", "guide":"請稍微抬頭",
     "match": lambda y,p: p < -PITCH_TH},
    {"id":"down",  "name":"低頭", "guide":"請稍微低頭",
     "match": lambda y,p: p > PITCH_TH},
]

print("=== 引導式人臉註冊 v2 ===")
person_id = input("請輸入編號（例如 person_03）：").strip()
faces_dir = os.path.join(DATA_DIR, person_id, "faces")
os.makedirs(faces_dir, exist_ok=True)
existing = [f for f in os.listdir(faces_dir) if f.endswith(".jpg")]
count = len(existing)
print(f"{person_id} 目前已有 {count} 張，新照片接續編號。")
print("提示：若要重新採集，可先刪除舊照片再跑。\n")

if not os.path.exists(LANDMARK_MODEL):
    print(f"找不到 {LANDMARK_MODEL}")
    exit()

cam_index = choose_camera()
if cam_index is None:
    exit()

base_opt = python.BaseOptions(model_asset_path=LANDMARK_MODEL)
opt = vision.FaceLandmarkerOptions(base_options=base_opt, num_faces=1)
landmarker = vision.FaceLandmarker.create_from_options(opt)
cap = cv2.VideoCapture(cam_index, cv2.CAP_DSHOW)
print("\n依畫面指示轉頭，維持姿勢直到擷取。按 q 結束。\n")

ti = 0                # 目前第幾個姿勢
shots_done = 0        # 目前姿勢已拍幾張
hold = 0              # 穩定計數
last_cap_time = 0     # 上次擷取時間（冷卻）
flash_until = 0       # 綠色閃爍到何時

while True:
    ret, frame = cap.read()
    if not ret:
        break
    h, w = frame.shape[:2]
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
    result = landmarker.detect(mp_img)

    all_done = ti >= len(POSES)
    status_msg = ""
    pose_matched = False

    if not all_done and result.face_landmarks:
        lm = result.face_landmarks[0]
        yaw, pitch = estimate_pose(lm, w, h)
        if yaw is not None:
            target = POSES[ti]
            box = face_box(lm, w, h)
            top, right, bottom, left = box
            face_w = right-left

            # 品質檢查
            if face_w < MIN_FACE_RATIO*w:
                status_msg = "請靠近一點"
                hold = 0
            else:
                face_region = frame[max(0,top):bottom, max(0,left):right]
                bright = face_region.mean() if face_region.size>0 else 0
                if bright < MIN_BRIGHT:
                    status_msg = "光線不足，請開燈或靠近光源"
                    hold = 0
                elif target["match"](yaw, pitch):
                    pose_matched = True
                    hold += 1
                    # 穩定夠久 + 冷卻過了 → 擷取
                    if hold >= STABLE_FRAMES and time.time()-last_cap_time > 0.5:
                        encs = face_recognition.face_encodings(rgb, [box])
                        if encs:
                            count += 1
                            path = os.path.join(faces_dir, f"img_{count:02d}.jpg")
                            cv2.imwrite(path, frame)
                            shots_done += 1
                            last_cap_time = time.time()
                            flash_until = time.time()+0.25
                            hold = 0
                            print(f"  ✓ {target['name']} 第{shots_done}張  存為 img_{count:02d}.jpg")
                            if shots_done >= SHOTS_PER_POSE:
                                ti += 1
                                shots_done = 0
                        else:
                            status_msg = "角度太偏，請回正一點"
                            hold = 0
                else:
                    hold = 0
    elif not result.face_landmarks:
        status_msg = "請將臉對準鏡頭"
        hold = 0

    # ---------- 畫面 ----------
    # 綠色擷取閃爍
    if time.time() < flash_until:
        overlay = frame.copy()
        cv2.rectangle(overlay, (0,0), (w,h), (0,255,0), -1)
        frame = cv2.addWeighted(overlay, 0.25, frame, 0.75, 0)

    if all_done:
        frame = put_cn(frame, "全部完成！", (w//2-120, h//2-30), (0,255,0), 50)
        cv2.imshow("Guided Enrollment v2", frame)
        cv2.waitKey(1800)
        print("\n5 個姿勢全部採集完成！")
        break

    target = POSES[ti]
    # 中央大指令
    frame = put_cn(frame, target["guide"], (w//2-160, 40), (255,255,255), 40, bg=(40,40,40))
    if status_msg:
        frame = put_cn(frame, status_msg, (w//2-140, 100), (0,180,255), 28, bg=(40,40,40))

    # 穩定進度環（右下）
    cx, cy, r = w-70, h-70, 40
    cv2.circle(frame, (cx,cy), r, (80,80,80), 3)
    if pose_matched and hold>0:
        ang = int(360*min(hold/STABLE_FRAMES,1))
        cv2.ellipse(frame, (cx,cy), (r,r), 0, -90, -90+ang, (0,255,0), 5)

    # 左側完成清單
    for i, p in enumerate(POSES):
        y0 = 150 + i*45
        if i < ti:
            mark, col = "✓", (0,220,0)
        elif i == ti:
            mark, col = "▶", (0,200,255)
        else:
            mark, col = "○", (150,150,150)
        frame = put_cn(frame, f"{mark} {p['name']}", (20, y0), col, 30)

    frame = put_cn(frame, f"{ti}/{len(POSES)}", (20, 150-45), (255,255,255), 30)

    cv2.imshow("Guided Enrollment v2", frame)
    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

cap.release()
cv2.destroyAllWindows()
landmarker.close()
print(f"\n註冊結束，{person_id} 共 {count} 張。")