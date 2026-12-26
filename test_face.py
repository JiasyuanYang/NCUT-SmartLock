import face_recognition
import numpy as np
import os

DATA_DIR = "data"

def load_person_encoding(person_folder):
    """讀取一個人資料夾裡所有照片，算出平均臉部向量"""
    faces_dir = os.path.join(DATA_DIR, person_folder, "faces")
    encodings = []
    for filename in os.listdir(faces_dir):
        path = os.path.join(faces_dir, filename)
        image = face_recognition.load_image_file(path)
        face_encs = face_recognition.face_encodings(image)
        if len(face_encs) == 0:
            print(f"  [警告] {filename} 裡沒偵測到臉，跳過")
            continue
        encodings.append(face_encs[0])
        print(f"  已讀取 {filename}")
    if len(encodings) == 0:
        return None
    return np.mean(encodings, axis=0)

# ① 註冊：把每個人的臉算成向量
print("=== 註冊階段 ===")
known = {}
for person in ["person_01", "person_02"]:
    print(f"註冊 {person}：")
    enc = load_person_encoding(person)
    if enc is not None:
        known[person] = enc

# ② 讀取測試照片
print("\n=== 驗證階段 ===")
test_image = face_recognition.load_image_file("test.jpg")
test_encs = face_recognition.face_encodings(test_image)
if len(test_encs) == 0:
    print("test.jpg 裡沒偵測到臉！")
    exit()
test_enc = test_encs[0]

# ③ 跟每個註冊的人算距離
print("test.jpg 跟各人的距離（越小越像）：")
for person, enc in known.items():
    distance = np.linalg.norm(enc - test_enc)
    print(f"  {person}: {distance:.4f}")

# ④ 判斷結果
best_person = min(known, key=lambda p: np.linalg.norm(known[p] - test_enc))
best_distance = np.linalg.norm(known[best_person] - test_enc)
THRESHOLD = 0.5

print(f"\n最接近的是：{best_person}（距離 {best_distance:.4f}）")
if best_distance < THRESHOLD:
    print(f"判定：這是 {best_person} ✓")
else:
    print(f"判定：陌生人（距離超過門檻 {THRESHOLD}）")