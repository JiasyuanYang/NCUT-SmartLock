import face_recognition
import numpy as np
import cv2
import os

DATA_DIR = "data"
THRESHOLD = 0.5

def load_known_people():
    known = {}
    for person in os.listdir(DATA_DIR):
        faces_dir = os.path.join(DATA_DIR, person, "faces")
        if not os.path.isdir(faces_dir):
            continue
        encodings = []
        for filename in os.listdir(faces_dir):
            path = os.path.join(faces_dir, filename)
            image = face_recognition.load_image_file(path)
            face_encs = face_recognition.face_encodings(image)
            if len(face_encs) > 0:
                encodings.append(face_encs[0])
        if encodings:
            known[person] = np.mean(encodings, axis=0)
            print(f"已載入 {person}（{len(encodings)} 張照片）")
    return known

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
        print("找不到任何攝影機！")
        return None
    if len(available) == 1:
        return available[0]
    choice = input(f"請輸入要用的攝影機編號 {available}：")
    return int(choice)

print("=== 載入註冊資料 ===")
known = load_known_people()
if not known:
    print("沒有任何註冊的人！")
    exit()

cam_index = choose_camera()
if cam_index is None:
    exit()

cap = cv2.VideoCapture(cam_index, cv2.CAP_DSHOW)
print("\n攝影機已開啟，對著鏡頭看看。按 q 離開。")

# 記住上一次的辨識結果，讓框穩定顯示
last_results = []      # 存放 (top,right,bottom,left,label,color)
frame_count = 0
DETECT_EVERY = 3       # 每 3 幀才重新辨識一次（加速 + 減少閃爍）

while True:
    ret, frame = cap.read()
    if not ret:
        break

    frame_count += 1

    # 只在特定幀重新辨識，其餘幀沿用上次結果
    if frame_count % DETECT_EVERY == 0:
        small = cv2.resize(frame, (0, 0), fx=0.25, fy=0.25)
        rgb_small = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        face_locations = face_recognition.face_locations(rgb_small)
        face_encodings = face_recognition.face_encodings(rgb_small, face_locations)

        last_results = []
        for (top, right, bottom, left), face_enc in zip(face_locations, face_encodings):
            best_person, best_distance = None, 999
            for person, enc in known.items():
                distance = np.linalg.norm(enc - face_enc)
                if distance < best_distance:
                    best_distance, best_person = distance, person

            if best_distance < THRESHOLD:
                label = f"{best_person} ({best_distance:.2f})"
                color = (0, 255, 0)
            else:
                label = f"stranger ({best_distance:.2f})"
                color = (0, 0, 255)

            last_results.append((top*4, right*4, bottom*4, left*4, label, color))

    # 每一幀都畫出「上次的結果」，所以框穩定不閃
    for (top, right, bottom, left, label, color) in last_results:
        cv2.rectangle(frame, (left, top), (right, bottom), color, 2)
        cv2.putText(frame, label, (left, top - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)

    cv2.imshow("Smart Lock - Face Recognition", frame)

    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

cap.release()
cv2.destroyAllWindows()