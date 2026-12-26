"""
智慧安全鎖 - 人臉辨識即時模組
偵測：MediaPipe (BlazeFace)  |  辨識：dlib ResNet (128維)
"""
import face_recognition
import numpy as np
import cv2
import os
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision

# ========== 參數設定 ==========
DATA_DIR = "data"
MODEL_PATH = "blaze_face_short_range.tflite"
THRESHOLD = 0.5          # 辨識門檻：距離小於此值才算「本人」
DETECT_EVERY = 3         # 每幾幀辨識一次（省 CPU、減少閃爍）
LOAD_CONFIDENCE = 0.4    # 載入照片時的偵測信心（較寬鬆，盡量救回照片）
LIVE_CONFIDENCE = 0.5    # 即時辨識時的偵測信心


# ========== 載入已註冊的人 ==========
def load_known_people():
    """掃描 data 資料夾，把每個人的照片算成平均臉部向量。
    用 MediaPipe 找臉（與拍照時一致），再交給 dlib 算 128 維向量。"""
    base_opt = python.BaseOptions(model_asset_path=MODEL_PATH)
    opt = vision.FaceDetectorOptions(base_options=base_opt,
                                     min_detection_confidence=LOAD_CONFIDENCE)
    img_detector = vision.FaceDetector.create_from_options(opt)

    known = {}
    for person in os.listdir(DATA_DIR):
        faces_dir = os.path.join(DATA_DIR, person, "faces")
        if not os.path.isdir(faces_dir):
            continue

        encodings = []
        for filename in os.listdir(faces_dir):
            if not filename.lower().endswith((".jpg", ".jpeg", ".png")):
                continue
            path = os.path.join(faces_dir, filename)
            image = face_recognition.load_image_file(path)   # RGB
            h, w = image.shape[:2]

            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=image)
            res = img_detector.detect(mp_img)
            if not res.detections:
                print(f"  [跳過] {person}/{filename}：偵測不到臉")
                continue

            bbox = res.detections[0].bounding_box
            left = max(0, bbox.origin_x)
            top = max(0, bbox.origin_y)
            right = min(w, bbox.origin_x + bbox.width)
            bottom = min(h, bbox.origin_y + bbox.height)
            face_locs = [(top, right, bottom, left)]

            encs = face_recognition.face_encodings(image, face_locs)
            if encs:
                encodings.append(encs[0])
            else:
                print(f"  [跳過] {person}/{filename}：算不出向量")

        if encodings:
            known[person] = np.mean(encodings, axis=0)
            print(f"已載入 {person}（{len(encodings)} 張照片）")

    img_detector.close()
    return known


# ========== 選擇攝影機 ==========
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
            choice = int(input(f"請輸入要用的攝影機編號 {available}："))
            if choice in available:
                return choice
        except ValueError:
            pass
        print("輸入無效，請重新輸入。")


# ========== 主程式 ==========
def main():
    print("=== 載入註冊資料 ===")
    known = load_known_people()
    if not known:
        print("沒有任何可用的註冊資料！請先跑 enroll_face_mp.py")
        return

    if not os.path.exists(MODEL_PATH):
        print(f"找不到模型檔 {MODEL_PATH}")
        return

    cam_index = choose_camera()
    if cam_index is None:
        print("找不到攝影機")
        return

    # 即時辨識用的偵測器
    base_opt = python.BaseOptions(model_asset_path=MODEL_PATH)
    opt = vision.FaceDetectorOptions(base_options=base_opt,
                                     min_detection_confidence=LIVE_CONFIDENCE)
    detector = vision.FaceDetector.create_from_options(opt)

    cap = cv2.VideoCapture(cam_index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print("攝影機開啟失敗")
        return
    print("\n攝影機已開啟。按 q 離開。")

    frame_count = 0
    last_results = []

    while True:
        ret, frame = cap.read()
        if not ret:
            print("讀取畫面失敗")
            break
        frame_count += 1
        h, w = frame.shape[:2]

        if frame_count % DETECT_EVERY == 0:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            result = detector.detect(mp_image)

            last_results = []
            for det in result.detections:
                bbox = det.bounding_box
                left = max(0, bbox.origin_x)
                top = max(0, bbox.origin_y)
                right = min(w, bbox.origin_x + bbox.width)
                bottom = min(h, bbox.origin_y + bbox.height)

                face_locs = [(top, right, bottom, left)]
                encs = face_recognition.face_encodings(rgb, face_locs)
                if not encs:
                    continue
                face_enc = encs[0]

                best_person, best_distance = None, 999.0
                for person, enc in known.items():
                    d = np.linalg.norm(enc - face_enc)
                    if d < best_distance:
                        best_distance, best_person = d, person

                if best_distance < THRESHOLD:
                    label = f"{best_person} ({best_distance:.2f})"
                    color = (0, 255, 0)
                else:
                    label = f"stranger ({best_distance:.2f})"
                    color = (0, 0, 255)

                last_results.append((top, right, bottom, left, label, color))

        for (top, right, bottom, left, label, color) in last_results:
            cv2.rectangle(frame, (left, top), (right, bottom), color, 2)
            cv2.putText(frame, label, (left, max(top - 10, 20)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)

        cv2.imshow("Smart Lock - Face Recognition", frame)
        if cv2.waitKey(1) & 0xFF == ord('q'):
            break

    cap.release()
    cv2.destroyAllWindows()
    detector.close()


if __name__ == "__main__":
    main()