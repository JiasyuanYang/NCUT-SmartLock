import face_recognition
import cv2
import os

DATA_DIR = "data"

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

# ---------- 輸入要註冊的人 ----------
print("=== 人臉註冊 ===")
person_id = input("請輸入要註冊的編號（例如 person_03）：").strip()

faces_dir = os.path.join(DATA_DIR, person_id, "faces")
os.makedirs(faces_dir, exist_ok=True)

# 看這個人已經有幾張照片（接續編號，不覆蓋）
existing = [f for f in os.listdir(faces_dir) if f.endswith(".jpg")]
start_num = len(existing)
print(f"{person_id} 目前已有 {start_num} 張照片，新照片從第 {start_num+1} 張開始。")

cam_index = choose_camera()
if cam_index is None:
    exit()

cap = cv2.VideoCapture(cam_index, cv2.CAP_DSHOW)
print("\n【操作說明】")
print("  對著鏡頭，變換角度（正臉、微左、微右、抬頭、低頭）")
print("  每擺好一個角度，按【空白鍵】拍一張")
print("  建議拍 5~10 張，涵蓋不同角度")
print("  拍完按【q】結束\n")

count = start_num

while True:
    ret, frame = cap.read()
    if not ret:
        break

    display = frame.copy()

    # 即時偵測臉，框出來讓你知道有沒有抓到
    small = cv2.resize(frame, (0, 0), fx=0.25, fy=0.25)
    rgb_small = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
    face_locations = face_recognition.face_locations(rgb_small)

    face_ok = len(face_locations) == 1  # 剛好一張臉才可拍
    for (top, right, bottom, left) in face_locations:
        top, right, bottom, left = top*4, right*4, bottom*4, left*4
        color = (0, 255, 0) if face_ok else (0, 165, 255)
        cv2.rectangle(display, (left, top), (right, bottom), color, 2)

    # 畫面上方提示
    if face_ok:
        msg = f"OK! Press SPACE to capture  ({count} saved)"
        msg_color = (0, 255, 0)
    elif len(face_locations) == 0:
        msg = "No face detected"
        msg_color = (0, 0, 255)
    else:
        msg = "Too many faces - only you in frame"
        msg_color = (0, 0, 255)
    cv2.putText(display, msg, (20, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, msg_color, 2)

    cv2.imshow("Face Enrollment - SPACE=capture  q=quit", display)

    key = cv2.waitKey(1) & 0xFF
    if key == ord(' '):          # 空白鍵拍照
        if face_ok:
            count += 1
            save_path = os.path.join(faces_dir, f"img_{count:02d}.jpg")
            cv2.imwrite(save_path, frame)   # 存原始畫面（不含框）
            print(f"  已儲存第 {count} 張：{save_path}")
        else:
            print("  沒有剛好一張臉，這張不拍。調整位置再按空白鍵。")
    elif key == ord('q'):        # q 結束
        break

cap.release()
cv2.destroyAllWindows()
print(f"\n註冊結束，{person_id} 現在共有 {count} 張照片。")