"""
使用者模組：管理「資料夾編號 ↔ 顯示姓名」的對照
資料夾用英文編號（避免編碼問題），顯示姓名可用中文
"""
import json
import os

DATA_DIR = "data"
NAMES_FILE = "user_names.json"


def load_names():
    """讀取 {編號: 顯示姓名} 對照表"""
    if os.path.exists(NAMES_FILE):
        try:
            with open(NAMES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"姓名檔讀取失敗：{e}")
    return {}


def save_names(names):
    """儲存對照表"""
    try:
        with open(NAMES_FILE, "w", encoding="utf-8") as f:
            json.dump(names, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        print(f"姓名檔儲存失敗：{e}")
        return False


def get_display_name(person_id):
    """取得顯示姓名；沒設定就回傳編號本身"""
    return load_names().get(person_id, person_id)


def set_display_name(person_id, name):
    """設定某人的顯示姓名"""
    names = load_names()
    names[person_id] = name
    return save_names(names)


def next_person_id():
    """自動產生下一個沒用過的編號，例如 person_05"""
    used = set()
    if os.path.isdir(DATA_DIR):
        for d in os.listdir(DATA_DIR):
            if d.startswith("person_") and os.path.isdir(os.path.join(DATA_DIR, d)):
                try:
                    used.add(int(d.split("_")[1]))
                except (IndexError, ValueError):
                    pass
    n = 1
    while n in used:
        n += 1
    return f"person_{n:02d}"


def list_users():
    """列出所有使用者，回傳 [(編號, 顯示姓名), ...]"""
    users = []
    if os.path.isdir(DATA_DIR):
        for d in sorted(os.listdir(DATA_DIR)):
            if os.path.isdir(os.path.join(DATA_DIR, d, "faces")):
                users.append((d, get_display_name(d)))
    return users


if __name__ == "__main__":
    print("使用者清單：")
    for pid, name in list_users():
        print(f"  {pid} → {name}")
    print(f"\n下一個可用編號：{next_person_id()}")