import face_recognition
import cv2
import os
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision

DATA_DIR = "data"
MODEL_PATH = "blaze_face_short_range.tflite"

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
    choice = input(f"請輸入要用的攝影機編號 {available}：")
    return int(choice)

print("=== 人臉註冊（MediaPipe 版）===")
person_id = input("請輸入要註冊的編號（例如 person_03）：").strip()
faces_dir = os.path.join(DATA_DIR, person_id, "faces")
os.makedirs(faces_dir, exist_ok=True)

existing = [f for f in os.listdir(faces_dir) if f.endswith(".jpg")]
start_num = len(existing)
print(f"{person_id} 目前已有 {start_num} 張照片，新照片從第 {start_num+1} 張開始。")

if not os.path.exists(MODEL_PATH):
    print(f"找不到模型檔 {MODEL_PATH}")
    exit()

cam_index = choose_camera()
if cam_index is None:
    exit()

base_options = python.BaseOptions(model_asset_path=MODEL_PATH)
options = vision.FaceDetectorOptions(base_options=base_options,
                                     min_detection_confidence=0.5)
detector = vision.FaceDetector.create_from_options(options)

cap = cv2.VideoCapture(cam_index, cv2.CAP_DSHOW)
print("\n【操作說明】")
print("  變換角度：正臉、左側、右側、抬頭、低頭、有戴/沒戴眼鏡")
print("  綠框出現時按【空白鍵】拍一張")
print("  建議拍 8~12 張，涵蓋各種角度")
print("  拍完按【q】結束\n")

count = start_num

while True:
    ret, frame = cap.read()
    if not ret:
        break
    display = frame.copy()
    h, w = frame.shape[:2]

    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
    result = detector.detect(mp_image)

    # 這次改成：只要 MediaPipe 偵測到臉，就允許拍（不再要求 dlib 也抓到）
    face_ok = len(result.detections) == 1

    for det in result.detections:
        bbox = det.bounding_box
        left = max(0, bbox.origin_x)
        top = max(0, bbox.origin_y)
        right = min(w, bbox.origin_x + bbox.width)
        bottom = min(h, bbox.origin_y + bbox.height)
        color = (0, 255, 0) if face_ok else (0, 165, 255)
        cv2.rectangle(display, (left, top), (right, bottom), color, 2)

    if face_ok:
        msg = f"OK! SPACE to capture  ({count} saved)"
        msg_color = (0, 255, 0)
    elif len(result.detections) == 0:
        msg = "No face detected"
        msg_color = (0, 0, 255)
    else:
        msg = "Too many faces"
        msg_color = (0, 0, 255)
    cv2.putText(display, msg, (20, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, msg_color, 2)

    cv2.imshow("Enrollment (MediaPipe) - SPACE=capture q=quit", display)

    key = cv2.waitKey(1) & 0xFF
    if key == ord(' '):
        if face_ok:
            # 拍照前，確認 dlib 也能從這張算出向量（不然存了也沒用）
            face_locs = [(top, right, bottom, left)]
            test_enc = face_recognition.face_encodings(rgb, face_locs)
            if test_enc:
                count += 1
                save_path = os.path.join(faces_dir, f"img_{count:02d}.jpg")
                cv2.imwrite(save_path, frame)
                print(f"  已儲存第 {count} 張：{save_path}")
            else:
                print("  這個角度 dlib 算不出向量（可能側太多），換小一點的角度再拍。")
        else:
            print("  沒有剛好一張臉，調整位置再按空白鍵。")
    elif key == ord('q'):
        break

cap.release()
cv2.destroyAllWindows()
print(f"\n註冊結束，{person_id} 現在共有 {count} 張照片。")