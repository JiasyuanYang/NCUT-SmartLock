"""
使用者管理頁
- 列出所有使用者：姓名、照片數、聲紋、指紋樣本
- ✏ 改名、👆 補登指紋、🗑 刪除
- 刪除不會真的消失：照片與聲紋移到 backup 資料夾，可手動搬回 data
"""
import os
import time
import shutil
import threading
import traceback
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, simpledialog

try:
    from modules import face_module, finger_module, user_module, telegram_module
    from modules.enroll_page import EnrollPage
except ImportError:
    import face_module
    import finger_module
    import user_module
    import telegram_module
    from enroll_page import EnrollPage

# ========== 顏色（集中在 modules/theme.py） ==========
try:
    from modules.theme import (BG, CARD, ACCENT, GREEN, RED, YELLOW, GRAY, WHITE, style_button)
except ImportError:
    from theme import (BG, CARD, ACCENT, GREEN, RED, YELLOW, GRAY, WHITE, style_button)
AVATAR_COLORS = ["#ff6b1a", "#f59e0b", "#ef4444", "#a855f7", "#10b981", "#3b82f6"]

DATA_DIR = "data"
BACKUP_DIR = "backup"


# ========== 資料操作 ==========
def user_stats(pid):
    """回傳 {photos, has_voice, fingers}"""
    pdir = os.path.join(DATA_DIR, pid)
    faces = os.path.join(pdir, "faces")
    photos = len([f for f in os.listdir(faces)
                  if f.lower().endswith((".jpg", ".jpeg", ".png"))]) if os.path.isdir(faces) else 0
    return {
        "photos": photos,
        "has_voice": os.path.exists(os.path.join(pdir, "voiceprint.npy")),
        "fingers": finger_module.fingers_of(pid),
        "telegram": telegram_module.chat_of(pid) is not None,
    }


def _remove_from_face_cache(pid, known):
    """從人臉快取移除這位使用者，避免下次啟動整個重算"""
    return face_module.remove_person(pid, known)


def delete_user(pid, known):
    """刪除使用者。回傳 (新的 known, 備份路徑, 指紋是否都從感測器刪除)"""
    name = user_module.get_display_name(pid)
    fids = finger_module.fingers_of(pid)

    # 1. 指紋：從 AS608 刪除並解除綁定
    all_deleted = True
    for fid in fids:
        if not finger_module.delete(fid):
            all_deleted = False

    # 2. 照片、錄音、聲紋：移到 backup（附一份說明）
    os.makedirs(BACKUP_DIR, exist_ok=True)
    dst = os.path.join(BACKUP_DIR, f"{pid}_{time.strftime('%Y%m%d_%H%M%S')}")
    src = os.path.join(DATA_DIR, pid)
    if os.path.isdir(src):
        shutil.move(src, dst)
        with open(os.path.join(dst, "說明.txt"), "w", encoding="utf-8") as f:
            f.write(f"姓名：{name}\n編號：{pid}\n刪除時間：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                    f"原指紋編號：{fids}\n\n"
                    f"還原方式：把這個資料夾改名為 {pid}，搬回 data 資料夾。\n"
                    f"（指紋無法還原，需要補登）\n")

    # 3. 顯示姓名
    names = user_module.load_names()
    names.pop(pid, None)
    user_module.save_names(names)

    # 4. 人臉快取
    known = _remove_from_face_cache(pid, known)
    return known, dst, all_deleted


# ========== 頁面 ==========
class UserPage:
    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.f_big = app.f_big
        self.f_normal = app.f_normal
        self.f_small = tkfont.Font(family="Microsoft JhengHei", size=11)
        self.f_avatar = tkfont.Font(family="Microsoft JhengHei", size=16, weight="bold")
        self.busy = False

    def _ui(self, fn):
        def run():
            try:
                fn()
            except tk.TclError:
                pass
        self.root.after(0, run)

    def _btn(self, parent, text, cmd, color=ACCENT, fg=WHITE, side="left"):
        b = style_button(tk.Button(parent, text=text, command=cmd, bg=color, fg=fg,
                                   font=self.f_small))
        b.pack(side=side, padx=4, ipadx=8, ipady=3)
        return b

    # ---------- 版面 ----------
    def start(self):
        self.app.stage = "users"
        self.app._clear_content()
        c = self.app.content

        head = tk.Frame(c, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="📋 使用者管理", font=self.f_big, bg=BG, fg=WHITE).pack(side="left")
        self.summary = tk.Label(head, text="", font=self.f_small, bg=BG, fg=GRAY)
        self.summary.pack(side="right")

        footer = tk.Frame(c, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        self._btn(footer, "返回主選單", self.app._show_menu)
        self._btn(footer, "＋ 註冊新使用者", self.app._start_enroll, GREEN, "#000000")
        tk.Label(footer, text="刪除的資料會移到 backup 資料夾", font=self.f_small,
                 bg=BG, fg=GRAY).pack(side="right")

        # 可捲動清單
        wrap = tk.Frame(c, bg=BG)
        wrap.pack(fill="both", expand=True, pady=(10, 0))
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0)
        sb = tk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.list_frame = tk.Frame(self.canvas, bg=BG)
        self.list_frame.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self._win = self.canvas.create_window((0, 0), window=self.list_frame, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfig(self._win, width=e.width))
        self.canvas.configure(yscrollcommand=sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

        self.refresh()

    def _on_wheel(self, e):
        try:
            if self.app.stage == "users":
                self.canvas.yview_scroll(int(-e.delta / 120), "units")
        except tk.TclError:
            pass

    def refresh(self):
        for w in self.list_frame.winfo_children():
            w.destroy()
        users = user_module.list_users()
        total_samples = 0
        if not users:
            tk.Label(self.list_frame, text="目前沒有使用者，按下方「＋ 註冊新使用者」開始",
                     font=self.f_normal, bg=BG, fg=GRAY).pack(pady=40)
        for i, (pid, name) in enumerate(users):
            st = user_stats(pid)
            total_samples += len(st["fingers"])
            self._row(i, pid, name, st)
        self.summary.config(text=f"共 {len(users)} 位使用者　·　指紋樣本 {total_samples} 個")
        self.canvas.yview_moveto(0)

    def _row(self, i, pid, name, st):
        card = tk.Frame(self.list_frame, bg=CARD)
        card.pack(fill="x", pady=4)

        # 頭像：姓名第一個字
        av = tk.Canvas(card, width=46, height=46, bg=CARD, highlightthickness=0)
        av.pack(side="left", padx=(12, 10), pady=10)
        av.create_oval(2, 2, 44, 44, fill=AVATAR_COLORS[i % len(AVATAR_COLORS)], outline="")
        av.create_text(23, 23, text=name[:1], fill="white", font=self.f_avatar)

        info = tk.Frame(card, bg=CARD)
        info.pack(side="left", fill="x", expand=True)
        top = tk.Frame(info, bg=CARD)
        top.pack(anchor="w")
        tk.Label(top, text=name, font=self.f_big, bg=CARD, fg=WHITE).pack(side="left")
        tk.Label(top, text=f"  {pid}", font=self.f_small, bg=CARD, fg=GRAY).pack(side="left")

        n_fingers = len(st["fingers"])
        finger_txt = f"👆 {n_fingers} 個樣本" if n_fingers else "👆 無指紋"
        parts = [
            (f"📷 {st['photos']} 張", WHITE if st["photos"] else RED),
            ("🎙 聲紋 ✓" if st["has_voice"] else "🎙 無聲紋", WHITE if st["has_voice"] else RED),
            (finger_txt, WHITE if n_fingers >= 3 else YELLOW if n_fingers else RED),
            ("📨 Telegram ✓" if st["telegram"] else "📨 未綁定",
             WHITE if st["telegram"] else YELLOW),
        ]
        line = tk.Frame(info, bg=CARD)
        line.pack(anchor="w")
        for text, color in parts:
            tk.Label(line, text=text, font=self.f_small, bg=CARD, fg=color).pack(
                side="left", padx=(0, 14))
        if 0 < n_fingers < 3:
            tk.Label(info, text="指紋樣本偏少，建議補登（新版一隻手指 3 個樣本）",
                     font=self.f_small, bg=CARD, fg=YELLOW).pack(anchor="w")
        elif n_fingers == 0:
            tk.Label(info, text="沒有指紋：開鎖時第一關無法通過",
                     font=self.f_small, bg=CARD, fg=RED).pack(anchor="w")

        # 按鈕分兩排，視窗不夠寬時才不會被擠掉
        btns = tk.Frame(card, bg=CARD)
        btns.pack(side="right", padx=10, pady=4)
        r1 = tk.Frame(btns, bg=CARD)
        r1.pack(anchor="e", pady=2)
        r2 = tk.Frame(btns, bg=CARD)
        r2.pack(anchor="e", pady=2)
        self._btn(r1, "📨 Telegram", lambda: self._telegram(pid, name, st), side="right")
        self._btn(r1, "🎙 補錄聲音", lambda: self._add_voice(pid, name, st), side="right")
        self._btn(r1, "👆 補登指紋", lambda: self._add_finger(pid), side="right")
        self._btn(r2, "🗑 刪除", lambda: self._delete(pid, name), "#4a1d24", RED, side="right")
        self._btn(r2, "✏ 改名", lambda: self._rename(pid, name), side="right")

    # ---------- 動作 ----------
    def _rename(self, pid, old):
        new = simpledialog.askstring("改名", f"「{old}」的新名字：", initialvalue=old,
                                     parent=self.root)
        if not new or not new.strip() or new.strip() == old:
            return
        user_module.set_display_name(pid, new.strip())
        self.app._set_status(f"已將「{old}」改名為「{new.strip()}」")
        self.refresh()

    def _add_finger(self, pid):
        ok, _ = finger_module.info()
        if not ok:
            messagebox.showerror("指紋裝置未連線",
                                 "連不到指紋裝置，請確認 ESP32 已開機並連上同一個熱點",
                                 parent=self.root)
            return
        page = EnrollPage(self.app, add_finger_to=pid, on_exit=self.app._show_users)
        self.app.enroll_page = page
        page.start()

    def _telegram(self, pid, name, st):
        if not telegram_module.get_token():
            messagebox.showinfo("Telegram", "請先到「系統設定」貼上 Bot Token 並儲存", parent=self.root)
            return
        if st["telegram"]:
            if messagebox.askyesno("Telegram", f"「{name}」已經綁定 Telegram。\n要解除綁定嗎？",
                                   parent=self.root):
                telegram_module.unbind(pid)
                self.app._set_status(f"已解除「{name}」的 Telegram 綁定")
                self.refresh()
            return
        BindDialog(self, pid, name)

    def _add_voice(self, pid, name, st):
        if st["has_voice"]:
            ans = messagebox.askyesnocancel(
                "補錄聲音",
                f"要怎麼更新「{name}」的聲音？\n\n"
                f"【是】補錄：保留原本的聲音，再多錄一組。\n"
                f"　　　感冒、聲音暫時變了時用這個，好了以後原本的聲音一樣能通過。\n\n"
                f"【否】重錄：用新錄音取代原本的（舊錄音會移到 backup 資料夾）。\n"
                f"　　　換了麥克風，或原本錄得不好時用這個。",
                parent=self.root)
            if ans is None:
                return
            replace = not ans
        else:
            replace = True                     # 本來沒有聲紋：直接錄一組
        page = EnrollPage(self.app, voice_for=pid, voice_replace=replace,
                          on_exit=self.app._show_users)
        self.app.enroll_page = page
        page.start()

    def _delete(self, pid, name):
        if self.busy:
            return
        st = user_stats(pid)
        if not messagebox.askyesno(
                "刪除使用者",
                f"確定要刪除「{name}」嗎？\n\n"
                f"・照片 {st['photos']} 張、聲紋 → 移到 backup 資料夾\n"
                f"・指紋 {len(st['fingers'])} 個樣本 → 從感測器刪除（無法還原）\n\n"
                f"刪除後此人將無法開鎖。",
                icon="warning", parent=self.root):
            return

        self.busy = True
        self.app._set_status(f"刪除「{name}」中…")
        known = dict(self.app.known)

        def work():
            try:
                new_known, dst, all_deleted = delete_user(pid, known)
                err = None
            except Exception as e:
                traceback.print_exc()
                new_known, dst, all_deleted, err = known, "", False, str(e)
            self._ui(lambda: self._deleted(name, new_known, dst, all_deleted, err))
        threading.Thread(target=work, daemon=True).start()

    def _deleted(self, name, known, dst, all_deleted, err):
        self.busy = False
        if err:
            messagebox.showerror("刪除失敗", err, parent=self.root)
            self.app._set_status(f"刪除「{name}」失敗：{err}")
        else:
            self.app.known = known
            msg = f"已刪除「{name}」，資料備份在 {dst}"
            if not all_deleted:
                msg += "（ESP32 未連線：感測器上的舊指紋已解除綁定，無法再用來開鎖）"
            self.app._set_status(msg)
        if self.app.stage == "users":
            self.refresh()


class BindDialog:
    """綁定 Telegram：畫面顯示 6 位綁定碼，使用者用手機傳給機器人就完成"""

    def __init__(self, page, pid, name):
        self.page, self.pid, self.name = page, pid, name
        self.code = telegram_module.new_bind_code()
        self.t0 = time.time()
        self.alive = True
        self.busy = False
        root = page.root
        self.win = tk.Toplevel(root)
        self.win.title("綁定 Telegram")
        self.win.configure(bg=BG)
        self.win.transient(root)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        f = page.f_normal
        tk.Label(self.win, text=f"綁定「{name}」的 Telegram", font=page.f_big,
                 bg=BG, fg=WHITE).pack(padx=30, pady=(20, 10))
        tk.Label(self.win, text="1. 用手機打開 Telegram，搜尋你的機器人並按「開始（Start）」\n"
                                "2. 傳送下面這組數字給機器人",
                 font=f, bg=BG, fg=GRAY, justify="left").pack(padx=30)
        tk.Label(self.win, text=" ".join(self.code), font=("Consolas", 32, "bold"),
                 bg=CARD, fg=GREEN, padx=20, pady=10).pack(pady=16)
        self.status = tk.Label(self.win, text="等待中…", font=f, bg=BG, fg=YELLOW)
        self.status.pack(pady=(0, 10))
        tk.Button(self.win, text="取消", command=self.close, font=f, bg=ACCENT, fg=WHITE,
                  relief="flat").pack(pady=(0, 20), ipadx=16)
        self.win.after(1500, self.poll)

    def poll(self):
        if not self.alive:
            return
        if time.time() - self.t0 > 180:
            self.status.config(text="超過 3 分鐘，請關閉後重新綁定", fg=RED)
            return
        if not self.busy:
            self.busy = True
            threading.Thread(target=self._work, daemon=True).start()
        self.win.after(2000, self.poll)

    def _work(self):
        state, info = telegram_module.poll_bind(self.pid, self.code)

        def show():
            self.busy = False
            if not self.alive:
                return
            if state == "ok":
                self.alive = False
                self.page.app._set_status(f"「{self.name}」已綁定 Telegram（{info}）")
                messagebox.showinfo("綁定成功", f"已綁定 {info} 的 Telegram", parent=self.win)
                self.win.destroy()
                try:
                    if self.page.app.stage == "users":    # 還停在使用者管理才更新畫面
                        self.page.refresh()
                except (AttributeError, tk.TclError):
                    pass
            elif state == "error":
                self.status.config(text=f"❌ {info}（會繼續重試）", fg=RED)
        try:
            self.page.root.after(0, show)
        except tk.TclError:
            pass

    def close(self):
        self.alive = False
        try:
            self.win.destroy()
        except tk.TclError:
            pass
