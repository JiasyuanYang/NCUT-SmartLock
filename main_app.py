"""
智慧安全鎖 - 主控台 GUI
註冊：指紋（3 部位多次採集）→ 人臉（5 角度）→ 聲紋（8 句），全部在主視窗內完成
管理：改名、補登指紋、刪除（資料移到 backup）
驗證：指紋（識別身份）→ 人臉（確認）→ 聲音（暗號＋聲紋）→ 開鎖（WiFi → ESP32）
"""
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox
import cv2
from PIL import Image, ImageTk
import os
import subprocess
import threading
import traceback
import time
import numpy as np
import requests

from modules import (face_module, voice_module, lock_module, config_module,
                     user_module, finger_module, telegram_module, wifi_module,
                     enroll_module)
from modules.enroll_page import EnrollPage
from modules.user_page import UserPage

# ========== 顏色主題（集中在 modules/theme.py） ==========
from modules import theme
from modules.theme import (BG, CARD, ACCENT, GREEN, RED, YELLOW, GRAY, WHITE,
                           SURFACE, BORDER, ORANGE, style_button)

FACE_PASS_FRAMES = 3      # 連續幾幀辨識成功才通過（ArcFace 穩定，3 幀就夠）
FACE_TIMEOUT_SEC = 20
STAGE_DELAY_MS = 400      # 關卡之間的停頓（讓使用者看到 ✓）
VOICE_AUTO_DELAY_MS = 700 # 進入聲音關後多久自動開始錄音
VOICE_RETRY_SEC = 2       # 聲音失敗後幾秒自動重錄
OTP_AUTO_SEC = 3          # 驗證碼送到後幾秒自動開始錄音（先看一下手機上的數字）
LOCKOUT_AFTER = 3         # 連續驗證失敗幾次後暫時鎖定
LOCKOUT_SEC = 60          # 第一次鎖定秒數，之後每多失敗一次加倍（上限 10 分鐘）
# 蜂鳴器（2026-12-26）：以前只有連續失敗 3 次才響，單次失敗完全沒聲音
WRONG_FINGER_BEEPS = 2    # 按錯指紋、聲音沒過（還有機會再試）：嗶嗶 2 聲
FAIL_BEEPS = 3            # 這次驗證失敗：嗶嗶嗶 3 聲
ALARM_BEEPS = 10          # 連續失敗 3 次、暫停驗證：長警報 10 聲（約 2.5 秒）
FINGER_POLL_MS = 150      # 每 0.15 秒向 ESP32 拿一次結果（掃描由 ESP32 在背景自己做）
FINGER_TIMEOUT_SEC = 30   # 指紋關逾時
FINGER_MAX_FAILS = 3      # 指紋不符幾次就失敗
# 自動待機（保全模式）：一直等人按指紋，驗證完自動回到待機，下一個人直接接著用
AUTO_BACK_OK_SEC = 4      # 開鎖成功後幾秒回到待機
AUTO_BACK_FAIL_SEC = 5    # 驗證失敗後幾秒回到待機
STANDBY_CAMERA_ON = True  # 待機時攝影機保持開著（人一按指紋，人臉關馬上可以開始；燈會一直亮）
MAX_EVENTS = 5            # 待機畫面顯示最近幾筆紀錄

STEPS = [("fingerprint", "① 指紋"), ("face", "② 人臉"), ("voice", "③ 聲音")]


class SmartLockApp:
    def __init__(self, root):
        self.root = root
        self.root.title("智慧安全鎖")
        self.root.geometry("1000x740")
        self.root.minsize(920, 700)
        self.root.configure(bg=BG)

        self.known = {}
        self.ready = False
        self.fail_streak = 0      # 連續驗證失敗次數（成功就歸零；Telegram 通知用）
        self.round_fails = 0      # 這一輪的失敗次數（滿 3 次就警報＋暫停，然後重新算）
        self.lock_count = 0       # 成功之前已經被暫停幾次（每次暫停時間加倍）
        self.lock_until = 0
        self.stage = "idle"
        self.enroll_page = None
        self._poll_busy = False
        self.armed = False        # 自動待機中
        self.auto_run = False     # 這次驗證是不是由待機自動開始的
        self.auto_token = 0
        self.events = []          # 最近的驗證紀錄 (時間, 文字, 成功?)

        self.identified_user = None
        self.otp = None
        self.identified_voiceprint = None
        self.face_candidate = None
        self.face_pass_count = 0
        self.face_elapsed = 0

        self.cfg = config_module.load_config()
        if self.cfg.get("camera_index") is not None:
            face_module.set_camera(self.cfg["camera_index"])
        if self.cfg.get("mic_index") is not None or self.cfg.get("mic_name"):
            voice_module.set_microphone(self.cfg.get("mic_index"), self.cfg.get("mic_name"))

        self.f_title = tkfont.Font(family="Microsoft JhengHei", size=28, weight="bold")
        self.f_big = tkfont.Font(family="Microsoft JhengHei", size=18, weight="bold")
        self.f_normal = tkfont.Font(family="Microsoft JhengHei", size=13)

        self._build_ui()
        self._load_models()

    def _name(self, person_id):
        return user_module.get_display_name(person_id) if person_id else "使用者"

    # ================= 基本介面 =================
    def _build_ui(self):
        self.lock_txt = "鎖：檢查中"
        self.f_hero = tkfont.Font(family=theme.FONT, size=30, weight="bold")
        self.f_small = tkfont.Font(family=theme.FONT, size=11)
        self.f_card = tkfont.Font(family=theme.FONT, size=14, weight="bold")
        self.f_brand = tkfont.Font(family=theme.FONT, size=16, weight="bold")
        self._build_nav()
        status = tk.Frame(self.root, bg=SURFACE)
        status.pack(side="bottom", fill="x")
        tk.Frame(status, bg=BORDER, height=1).pack(fill="x", side="top")
        self.status_dot = tk.Label(status, text="●", font=self.f_small, bg=SURFACE, fg=YELLOW)
        self.status_dot.pack(side="left", padx=(16, 4), pady=8)
        self.status_label = tk.Label(status, text="系統載入中...", font=self.f_small,
                                     bg=SURFACE, fg=GRAY, anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)
        self.content = tk.Frame(self.root, bg=BG)
        self.content.pack(fill="both", expand=True, padx=36, pady=(6, 8))
        self._show_menu()

    # ---------- 導覽列 ----------
    def _build_nav(self):
        nav = tk.Frame(self.root, bg=BG)
        nav.pack(side="top", fill="x", padx=36, pady=(14, 6))
        self.logo_img = theme.load_logo(44)
        self.icon_img = theme.load_logo(64)
        if self.icon_img is not None:
            try:
                self.root.iconphoto(True, self.icon_img)
            except tk.TclError:
                pass
        left = tk.Frame(nav, bg=BG)
        left.pack(side="left")
        if self.logo_img is not None:
            tk.Label(left, image=self.logo_img, bg=BG).pack(side="left", padx=(0, 10))
        txt = tk.Frame(left, bg=BG)
        txt.pack(side="left")
        brand = tk.Frame(txt, bg=BG)
        brand.pack(anchor="w")
        tk.Label(brand, text="Smart", font=self.f_brand, bg=BG, fg=WHITE).pack(side="left")
        tk.Label(brand, text="Lock", font=self.f_brand, bg=BG, fg=ORANGE).pack(side="left")
        tk.Label(txt, text="國立勤益科技大學　電子工程系　實務專題", font=self.f_small,
                 bg=BG, fg=GRAY).pack(anchor="w")

        right = tk.Frame(nav, bg=BG)
        right.pack(side="right")
        self.nav_links = {}
        for key, text, cmd in (("home", "首頁", self._show_menu),
                               ("users", "使用者管理", self._show_users),
                               ("settings", "系統設定", self._show_settings)):
            lbl = tk.Label(right, text=text, font=self.f_normal, bg=BG, fg=GRAY, cursor="hand2",
                           padx=12)
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda e, c=cmd: self._nav_go(c))
            lbl.bind("<Enter>", lambda e, w=lbl: w.config(fg=WHITE))
            lbl.bind("<Leave>", lambda e, k=key, w=lbl: w.config(
                fg=ORANGE if self.nav_active == k else GRAY))
            self.nav_links[key] = lbl
        self.nav_active = "home"
        b = tk.Button(right, text="開始驗證  ↗", font=self.f_normal, bg=WHITE, fg="#111111",
                      command=lambda: self._nav_go(self._start_verify))
        style_button(b)
        b.pack(side="left", padx=(14, 0), ipadx=14, ipady=5)
        tk.Frame(self.root, bg=BORDER, height=1).pack(side="top", fill="x")

    def _set_nav(self, key):
        self.nav_active = key
        for k, lbl in self.nav_links.items():
            lbl.config(fg=ORANGE if k == key else GRAY)

    def _busy(self):
        """註冊或驗證進行中：不能直接跳頁（註冊要透過「取消」才會把資料清乾淨）"""
        if self.enroll_page is not None and getattr(self.enroll_page, "alive", False):
            return "註冊進行中，請先完成或按「取消」"
        return None                   # 驗證中途離開沒關係（不會留下資料），直接切頁

    def _nav_go(self, cmd):
        why = self._busy()
        if why:
            self._set_status(why)
            return
        if self.armed:
            self._disarm()                # 點導覽列＝離開自動待機
        cmd()

    def _load_models(self):
        """人臉、聲音模型同時載入；ESP32 狀態另外檢查，不拖慢開機"""
        t0 = time.time()
        done = {"face": False, "voice": False}
        errors = []
        lock_txt = ["鎖：檢查中"]

        def finish(part):
            done[part] = True
            if all(done.values()):
                if errors:
                    self._set_status(f"載入失敗：{errors[0]}")
                    return
                self.ready = True
                self.boot_sec = time.time() - t0
                print(f"[開機] 模型載入完成 {self.boot_sec:.1f} 秒")
                self._show_ready(lock_txt[0])
                # 開機完成後，背景先把註冊要用的人臉模型準備好（進註冊頁才不會卡一下）
                self.root.after(1500, enroll_module.preload)

        def load_face():
            try:
                self.known = face_module.load_known_people()
            except Exception as e:
                traceback.print_exc()
                errors.append(f"人臉：{e}")
            self.root.after(0, lambda: finish("face"))

        def load_voice():
            try:
                voice_module.load_voice_models()
                voice_module.prepare_all([p for p, _ in user_module.list_users()])
            except Exception as e:
                traceback.print_exc()
                errors.append(f"聲音：{e}")
            self.root.after(0, lambda: finish("voice"))

        def check_lock():
            ok, _ = lock_module.status()
            if not ok and self.cfg.get("auto_lock_wifi", True) and wifi_module.supported() \
                    and wifi_module.lock_wifi_visible():
                # 找不到門鎖，但附近有門鎖 WiFi：自動把電腦切過去
                lock_txt[0] = f"鎖：連線到 {wifi_module.LOCK_SSID} 中…"
                if self.ready:
                    self._show_ready(lock_txt[0])
                ok, msg = wifi_module.connect_lock_wifi()
                print(f"[門鎖] 自動連線門鎖 WiFi：{msg}")
            lock_txt[0] = f"鎖：已連線（{lock_module.via()}）" if ok else "鎖：未連線"
            if self.ready:
                self._show_ready(lock_txt[0])

        self._set_status("載入模型中…")
        for fn in (load_face, load_voice, check_lock):
            threading.Thread(target=fn, daemon=True).start()

    def _show_ready(self, lock_txt):
        self.lock_txt = lock_txt
        if self.stage == "idle" and getattr(self, "home_cards", None):
            self.root.after(0, self._refresh_home)
        names = [self._name(p) for p in sorted(self.known.keys())]
        self._set_status(f"就緒　{lock_txt}　已註冊：{', '.join(names) or '無'}")

    def _set_status(self, text):
        def run():
            self.status_label.config(text=text)
            bad = any(k in text for k in ("失敗", "未連線", "找不到", "錯誤", "鎖定"))
            ok = any(k in text for k in ("就緒", "已開鎖", "完成", "已連線"))
            self.status_dot.config(fg=RED if bad else GREEN if ok else YELLOW)
        self.root.after(0, run)

    def _clear_content(self):
        for w in self.content.winfo_children():
            w.destroy()

    @staticmethod
    def _clear_frame(frame):
        for w in frame.winfo_children():
            w.destroy()

    def _style_option(self, om):
        """下拉選單改成深色"""
        om.config(bg=CARD, fg=WHITE, activebackground=theme.CARD_HOVER, activeforeground=WHITE,
                  highlightthickness=1, highlightbackground=BORDER, relief="flat", bd=0,
                  font=self.f_normal, anchor="w", padx=10, pady=4, cursor="hand2")
        om["menu"].config(bg=CARD, fg=WHITE, activebackground=ORANGE, activeforeground=WHITE,
                          font=self.f_normal, bd=0)
        return om

    def _back_button(self, parent=None):
        style_button(tk.Button(parent or self.content, text="返回主選單", font=self.f_normal,
                               bg=ACCENT, fg=WHITE, command=self._show_menu)).pack(
            pady=20, ipadx=15, ipady=6)

    def _small_button(self, parent, text, cmd, color=ACCENT, fg=WHITE):
        style_button(tk.Button(parent, text=text, font=self.f_normal, bg=color, fg=fg,
                               command=cmd)).pack(side="left", padx=5, ipadx=12, ipady=5)

    def _build_steps(self):
        frame = tk.Frame(self.content, bg=BG)
        frame.pack(pady=(4, 6))
        self.step_labels = {}
        for i, (key, name) in enumerate(STEPS):
            if i:
                tk.Label(frame, text="──", font=self.f_small, bg=BG, fg=BORDER).pack(side="left")
            lbl = tk.Label(frame, text=f"○  {name}", font=self.f_normal, bg=CARD, fg=GRAY,
                           padx=14, pady=5)
            lbl.pack(side="left", padx=2)
            self.step_labels[key] = (lbl, name)

    def _update_step(self, key, state):
        lbl, name = self.step_labels[key]
        marks = {"doing": ("●", ORANGE, theme.ORANGE_DARK), "pass": ("✓", GREEN, CARD),
                 "fail": ("✕", RED, CARD), "skip": ("⊘", GRAY, CARD), "wait": ("○", GRAY, CARD)}
        mark, color, bg = marks[state]
        lbl.config(text=f"{mark}  {name}", fg=color, bg=bg)

    # ================= 主選單 =================
    def _show_menu(self):
        self._disarm()                    # 回主選單＝離開自動待機
        self.stage = "idle"
        self.enroll_page = None
        face_module.close_camera()
        self._clear_content()
        self._set_nav("home")
        c = self.content

        # ----- 主視覺：盾牌＋六個大圖示 -----
        cv = tk.Canvas(c, width=760, height=340, bg=BG, highlightthickness=0)
        cv.pack(pady=(4, 0))
        self._draw_hero(cv)

        btns = tk.Frame(c, bg=BG)
        btns.pack(pady=(0, 14))
        style_button(tk.Button(btns, text="🔓  開始驗證", font=self.f_big, bg=ORANGE, fg=WHITE,
                               command=self._start_verify)).pack(side="left", ipadx=26, ipady=6)
        style_button(tk.Button(btns, text="👤  註冊使用者", font=self.f_big, bg=ACCENT, fg=WHITE,
                               command=self._start_enroll)).pack(side="left", padx=14,
                                                                  ipadx=20, ipady=6)

        # ----- 三張狀態卡 -----
        cards = tk.Frame(c, bg=BG)
        cards.pack(fill="x")
        self.home_cards = {}
        spec = [("finger", "finger", "01  指紋辨識", "AS608 感測器，識別是誰"),
                ("face", "face", "02  人臉確認", "ArcFace 模型，戴口罩也認得"),
                ("voice", "mic", "03  聲紋＋驗證碼", "ECAPA 聲紋＋Telegram 4 碼")]
        for i, (key, icon, title, desc) in enumerate(spec):
            cards.grid_columnconfigure(i, weight=1, uniform="card")
            card = tk.Canvas(cards, height=150, bg=BG, highlightthickness=0)
            card.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 8, 0 if i == 2 else 8))
            card.bind("<Configure>", lambda e, cv=card, k=key, ic=icon, t=title, d=desc:
                      self._draw_card(cv, k, ic, t, d))
            self.home_cards[key] = card

    def _draw_hero(self, cv):
        cx, cy = 380, 150
        spots = [(-270, -95, "finger", "指紋"), (-300, 30, "face", "人臉"), (-170, 112, "mic", "聲紋"),
                 (270, -95, "send", "Telegram"), (300, 30, "wifi", "WiFi"), (170, 112, "chip", "ESP32")]
        cv.create_oval(cx - 310, cy - 130, cx + 310, cy + 130, outline="#1d1d24", width=1)
        cv.create_oval(cx - 210, cy - 88, cx + 210, cy + 88, outline="#1d1d24", width=1)
        for dx, dy, _, _ in spots:
            cv.create_line(cx, cy, cx + dx, cy + dy, fill="#2a2a33", width=2, dash=(4, 5))
        theme.draw_shield(cv, cx, cy - 6, 78, icon="power")
        cv.create_text(cx, cy + 112, text="點盾牌啟動自動待機", font=self.f_small, fill=GRAY)

        def on_shield(e):
            return (e.x - cx) ** 2 + (e.y - cy) ** 2 < 85 ** 2
        cv.bind("<Motion>", lambda e: cv.config(cursor="hand2" if on_shield(e) else ""))
        cv.bind("<Button-1>", lambda e: self._arm() if on_shield(e) else None)
        for i, (dx, dy, kind, label) in enumerate(spots):
            mx, my = cx + dx * 0.55, cy + dy * 0.55
            cv.create_oval(mx - 4, my - 4, mx + 4, my + 4, fill=ORANGE, outline="")
            theme.node(cv, cx + dx, cy + dy, kind, size=74, active=(i < 3))
            cv.create_text(cx + dx, cy + dy + 52, text=label, font=self.f_small, fill=GRAY)

    def _card_status(self, key):
        if key == "finger":
            ok = "已連線" in self.lock_txt
            return ("● " + self.lock_txt.replace("鎖：", "門鎖：")), (GREEN if ok else YELLOW)
        if key == "face":
            n = len(self.known)
            return (f"● 已註冊 {n} 人" if self.ready else "● 模型載入中…"), (GREEN if n else YELLOW)
        on = bool(self.cfg.get("telegram_otp", True)) and bool(self.cfg.get("telegram_token"))
        return ("● Telegram 驗證碼：開啟" if on else "● 固定暗號模式"), (GREEN if on else GRAY)

    def _draw_card(self, cv, key, icon, title, desc):
        try:
            cv.delete("all")
            w, h = cv.winfo_width(), cv.winfo_height()
            if w < 50:
                return
            theme.round_rect(cv, 1, 1, w - 1, h - 1, r=18, fill=CARD, outline=BORDER)
            theme.round_rect(cv, 20, 20, 64, 64, r=12, fill=theme.ORANGE_DARK, outline="")
            theme.draw_icon(cv, icon, 42, 42, 12, ORANGE)
            cv.create_text(80, 32, text=title, font=self.f_card, fill=WHITE, anchor="w")
            cv.create_text(80, 56, text=desc, font=self.f_small, fill=GRAY, anchor="w")
            text, color = self._card_status(key)
            cv.create_line(20, 92, w - 20, 92, fill=BORDER)
            cv.create_text(20, 118, text=text, font=self.f_small, fill=color, anchor="w")
        except tk.TclError:
            pass

    def _refresh_home(self):
        for key, cv in getattr(self, "home_cards", {}).items():
            try:
                cv.event_generate("<Configure>")
            except tk.TclError:
                pass

    # ================= 使用者管理（交給 UserPage） =================
    def _show_users(self):
        self._disarm()
        self.enroll_page = None
        self.home_cards = {}
        face_module.close_camera()
        self._set_nav("users")
        UserPage(self).start()

    # ================= 註冊（交給 EnrollPage） =================
    def _start_enroll(self):
        self._disarm()
        if not self.ready:
            self._set_status("模型尚未載入完成，請稍候再試")
            return
        self.home_cards = {}
        self._set_nav("users")
        self.enroll_page = EnrollPage(self)
        self.enroll_page.start()

    # ================= 系統設定 =================
    def _show_settings(self):
        self._disarm()
        self.home_cards = {}
        self.enroll_page = None
        face_module.close_camera()
        self.stage = "settings"
        self._set_nav("settings")
        self._clear_content()
        outer = self.content
        tk.Label(outer, text="⚙️ 系統設定", font=self.f_big,
                 bg=BG, fg=WHITE).pack(pady=(10, 4))

        # 按鈕固定在最下面，不會被內容擠出視窗
        footer = tk.Frame(outer, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(6, 4))
        bar = tk.Frame(footer, bg=BG)
        bar.pack()
        self._small_button(bar, "💾 儲存設定", self._save_settings, GREEN, "#000000")
        self._small_button(bar, "🔄 重建人臉快取", self._rebuild_cache)
        self._small_button(bar, "返回主選單", self._show_menu)

        # 中間的設定內容可以捲動（滑鼠滾輪）
        wrap = tk.Frame(outer, bg=BG)
        wrap.pack(fill="both", expand=True)
        canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0)
        sb = tk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def wheel(e):
            try:
                canvas.yview_scroll(int(-e.delta / 120), "units")
            except tk.TclError:
                pass
        canvas.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", wheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))

        self.content = inner          # 下面的元件都放進可捲動的區域
        try:
            self._build_settings()
        finally:
            self.content = outer

    def _build_settings(self):
        self._build_conn_panel(self.content)

        tk.Label(self.content, text="攝影機", font=self.f_normal,
                 bg=BG, fg=YELLOW, anchor="w").pack(fill="x", pady=(10, 2))
        cams = face_module.list_cameras()
        cam_options = ["（自動偵測）"] + [f"{i}: {n}" for i, n in cams.items()]
        cur_cam = self.cfg.get("camera_index")
        self.cam_var = tk.StringVar(
            value=f"{cur_cam}: {cams.get(cur_cam, '')}"
            if cur_cam is not None and cur_cam in cams else "（自動偵測）")
        self._style_option(tk.OptionMenu(self.content, self.cam_var, *cam_options)).pack(
            fill="x", pady=2)

        tk.Label(self.content, text="麥克風", font=self.f_normal,
                 bg=BG, fg=YELLOW, anchor="w").pack(fill="x", pady=(10, 2))
        mics = voice_module.list_microphones()
        mic_options = ["（自動偵測）"] + [f"{i}: {n}" for i, n in mics]
        # 設定裡有指定麥克風時，顯示「用名稱找到的」目前編號（插拔裝置後編號可能變了）
        cur_mic = voice_module.get_microphone() if (
            self.cfg.get("mic_index") is not None or self.cfg.get("mic_name")) else None
        mic_name = dict(mics).get(cur_mic, "")
        self.mic_var = tk.StringVar(
            value=f"{cur_mic}: {mic_name}"
            if cur_mic is not None and mic_name else "（自動偵測）")
        self._style_option(tk.OptionMenu(self.content, self.mic_var, *mic_options)).pack(
            fill="x", pady=2)
        mrow = tk.Frame(self.content, bg=BG)
        mrow.pack(fill="x", pady=(4, 0))
        self._small_button(mrow, "🎙 測試麥克風（3 秒）", self._mic_test)
        if os.name == "nt":
            self._small_button(mrow, "開啟 Windows 錄音設定", self._open_sound_settings, BG, GRAY)
        self.mic_meter = tk.Canvas(self.content, height=22, bg=BG, highlightthickness=0)
        self.mic_meter.pack(fill="x", pady=(6, 0))
        self.mic_result = tk.Label(self.content, text="換麥克風或調整音量後，按一下測試：錄音時唸「我是本人，請幫我開門」",
                                   font=self.f_small, bg=BG, fg=GRAY, anchor="w", justify="left")
        self.mic_result.pack(fill="x")

        tk.Label(self.content, text="開鎖裝置（ESP32）", font=self.f_normal,
                 bg=BG, fg=YELLOW, anchor="w").pack(fill="x", pady=(10, 2))
        self.lock_status_label = tk.Label(self.content, text="檢查中...", font=self.f_normal,
                                          bg=BG, fg=GRAY, anchor="w", justify="left")
        self.lock_status_label.pack(fill="x")
        self._refresh_lock_status()

        row = tk.Frame(self.content, bg=BG)
        row.pack(fill="x", pady=4)
        self._small_button(row, "🔄 重新檢查", self._refresh_lock_status)
        self._small_button(row, "🔓 測試開鎖", self._test_unlock)
        self._small_button(row, "🔔 測試蜂鳴器", self._test_beep)

        # 電腦直接連門鎖自己的 WiFi（任何電腦都能用，不用熱點）
        crow = tk.Frame(self.content, bg=BG)
        crow.pack(fill="x", pady=(8, 2))
        self._small_button(crow, f"📶 電腦連到門鎖 WiFi（{wifi_module.LOCK_SSID}）",
                           self._connect_lock_wifi, GREEN, "#000000")
        tk.Label(self.content,
                 text=f"任何電腦連上 WiFi「{wifi_module.LOCK_SSID}」（密碼 {wifi_module.LOCK_PASS}）"
                      f"就能直接使用，不用手機熱點",
                 font=self.f_normal, bg=BG, fg=GRAY, anchor="w").pack(fill="x")
        self.auto_wifi_var = tk.BooleanVar(value=self.cfg.get("auto_lock_wifi", True))
        tk.Checkbutton(self.content, text="開程式時找不到門鎖，自動把電腦切到門鎖 WiFi",
                       variable=self.auto_wifi_var, font=self.f_normal, bg=BG, fg=WHITE,
                       selectcolor=CARD, activebackground=BG, activeforeground=WHITE,
                       highlightthickness=0, bd=0,
                       anchor="w").pack(fill="x")

        # 門鎖上網用的熱點（選填）：讓連上門鎖 WiFi 的電腦也能上網，Telegram 驗證碼才送得出去
        tk.Label(self.content, text="門鎖上網用的熱點（選填，Telegram 驗證碼需要網路）",
                 font=self.f_normal, bg=BG, fg=YELLOW, anchor="w").pack(fill="x", pady=(10, 2))
        wrow = tk.Frame(self.content, bg=BG)
        wrow.pack(fill="x", pady=(2, 2))
        tk.Label(wrow, text="熱點名稱", font=self.f_normal, bg=BG, fg=WHITE).pack(side="left")
        self.ssid_var = tk.StringVar()
        tk.Entry(wrow, textvariable=self.ssid_var, width=16, font=self.f_normal).pack(
            side="left", padx=(4, 10))
        tk.Label(wrow, text="密碼", font=self.f_normal, bg=BG, fg=WHITE).pack(side="left")
        self.wpass_var = tk.StringVar()
        tk.Entry(wrow, textvariable=self.wpass_var, width=14, show="●",
                 font=self.f_normal).pack(side="left", padx=(4, 10))
        self._small_button(wrow, "設定熱點", self._switch_wifi)
        self._small_button(wrow, "不連熱點", self._wifi_off, BG, GRAY)

        tk.Label(self.content, text="Telegram 驗證碼", font=self.f_normal,
                 bg=BG, fg=YELLOW, anchor="w").pack(fill="x", pady=(10, 2))
        trow = tk.Frame(self.content, bg=BG)
        trow.pack(fill="x", pady=2)
        tk.Label(trow, text="Bot Token", font=self.f_normal, bg=BG, fg=WHITE).pack(side="left")
        self.tg_token_var = tk.StringVar(value=self.cfg.get("telegram_token", ""))
        tk.Entry(trow, textvariable=self.tg_token_var, width=30, show="●",
                 font=self.f_normal).pack(side="left", padx=(4, 10))
        self._small_button(trow, "🔍 測試", self._test_telegram)
        self.tg_otp_var = tk.BooleanVar(value=self.cfg.get("telegram_otp", True))
        tk.Checkbutton(self.content, text="已綁定 Telegram 的人要唸驗證碼（送不出去就拒絕）；沒綁定的人用固定暗號",
                       variable=self.tg_otp_var, font=self.f_normal, bg=BG, fg=WHITE,
                       selectcolor=CARD, activebackground=BG, activeforeground=WHITE,
                       highlightthickness=0, bd=0,
                       anchor="w").pack(fill="x")
        self.tg_status = tk.Label(self.content, text="", font=self.f_normal, bg=BG, fg=GRAY,
                                  anchor="w")
        self.tg_status.pack(fill="x", pady=(0, 10))

    def _refresh_lock_status(self):
        self.lock_status_label.config(text="檢查中...", fg=GRAY)

        def work():
            lock_module.forget()              # 重新找一次（WiFi 可能剛換過）
            ok, msg = lock_module.status()
            fok, fd = finger_module.info() if ok else (False, "")
            text = ("✅ " if ok else "❌ ") + msg
            if ok:
                text += (f"\n✅ 指紋模組：已存 {fd.get('count')} 枚（容量 {fd.get('capacity')}）"
                         if fok else f"\n❌ {fd}")

            def show():
                try:
                    self.lock_status_label.config(text=text, fg=GREEN if ok and fok else RED)
                except tk.TclError:
                    pass
                self._conn_refresh_now()
            self.root.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    # ---------- 連線狀態面板（設定頁最上面，每 5 秒自動更新） ----------
    CONN_ROWS = (("pc", "電腦 WiFi"), ("lock", "門鎖"), ("sta", "門鎖上網熱點"),
                 ("net", "網路／Telegram"))

    def _build_conn_panel(self, parent):
        box = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        box.pack(fill="x", pady=(6, 4), ipady=4)
        head = tk.Frame(box, bg=CARD)
        head.pack(fill="x", padx=14, pady=(8, 4))
        tk.Label(head, text="📡 連線狀態", font=self.f_normal, bg=CARD, fg=WHITE).pack(side="left")
        self.conn_time = tk.Label(head, text="檢查中…", font=self.f_small, bg=CARD, fg=GRAY)
        self.conn_time.pack(side="right")
        self.conn_rows = {}
        for key, title in self.CONN_ROWS:
            r = tk.Frame(box, bg=CARD)
            r.pack(fill="x", padx=14, pady=2)
            dot = tk.Label(r, text="●", font=self.f_normal, bg=CARD, fg=GRAY)
            dot.pack(side="left")
            tk.Label(r, text=title, font=self.f_normal, bg=CARD, fg=GRAY, width=14,
                     anchor="w").pack(side="left", padx=(6, 0))
            val = tk.Label(r, text="檢查中…", font=self.f_normal, bg=CARD, fg=WHITE, anchor="w",
                           justify="left")
            val.pack(side="left", fill="x", expand=True)
            self.conn_rows[key] = (dot, val)
        self.conn_busy = False
        self.conn_gen = getattr(self, "conn_gen", 0) + 1       # 換頁再回來時，舊的計時停掉
        self._conn_poll(self.conn_gen)

    def _conn_alive(self):
        try:
            return self.stage == "settings" and self.conn_time.winfo_exists()
        except (tk.TclError, AttributeError):
            return False

    def _conn_poll(self, gen):
        if gen != self.conn_gen or not self._conn_alive():
            return
        self._conn_refresh_now()
        self.root.after(5000, lambda: self._conn_poll(gen))

    def _conn_refresh_now(self):
        if not self._conn_alive() or self.conn_busy:
            return
        self.conn_busy = True

        def work():
            res = {}
            try:
                res = self._conn_check()
            except Exception as e:
                traceback.print_exc()
                res = {"error": str(e)}
            self.root.after(0, lambda: self._conn_show(res))
        threading.Thread(target=work, daemon=True).start()

    def _conn_check(self):
        """在背景執行：查電腦 WiFi、門鎖、門鎖上網熱點、網路"""
        out = {"pc": wifi_module.current_wifi(), "lock": None, "wifi": None}
        t0 = time.time()
        try:
            try:
                out["wifi"] = lock_module._call("/wifi/info", _timeout=2.5)
            except requests.exceptions.HTTPError:          # 舊版韌體沒有 /wifi/info
                lock_module._call("/status", _timeout=2.5)
            out["lock"] = {"ms": int((time.time() - t0) * 1000), "via": lock_module.via(),
                           "ip": lock_module._cached_ip}
        except Exception:
            pass
        out["net"] = wifi_module.internet_ok()
        return out

    def _conn_show(self, res):
        self.conn_busy = False
        if not self._conn_alive():
            return

        def put(key, level, text):
            dot, val = self.conn_rows[key]
            color = {"ok": GREEN, "warn": YELLOW, "bad": RED}.get(level, GRAY)
            dot.config(fg=color)
            val.config(text=text, fg=WHITE if level == "ok" else color)

        if "error" in res:
            self.conn_time.config(text=f"檢查失敗：{res['error']}", fg=RED)
            return
        lock_ssid = wifi_module.LOCK_SSID
        pc, lock, w = res["pc"], res["lock"], res["wifi"]
        if not wifi_module.supported():
            put("pc", "", "（只有 Windows 能查）")
        elif pc is None:
            put("pc", "bad", "沒有連 WiFi")
        else:
            sig = f"（訊號 {pc['signal']}%）" if pc.get("signal") is not None else ""
            put("pc", "ok" if pc["ssid"] == lock_ssid else "warn",
                f"{pc['ssid']}{sig}" + ("" if pc["ssid"] == lock_ssid else
                                        "　← 不是門鎖 WiFi，找不到門鎖時請按下方「電腦連到門鎖 WiFi」"))

        if lock is None:
            put("lock", "bad", "未連線：電腦要連到 WiFi「%s」，並確認門鎖有通電" % lock_ssid)
        else:
            put("lock", "ok" if lock["ms"] < 800 else "warn",
                f"已連線　{lock['via'] or ''} {lock['ip'] or ''}　延遲 {lock['ms']} ms"
                + ("（偏慢）" if lock["ms"] >= 800 else ""))

        if lock is None:
            put("sta", "", "—（要先連上門鎖）")
        elif w is None or "ap_ssid" not in w:
            put("sta", "warn", "韌體是舊版，燒錄新版後才看得到")
        elif w.get("sta_off"):
            put("sta", "", "不連熱點（只用門鎖 WiFi）")
        elif w.get("sta"):
            share = "，已分享網路給電腦" if w.get("napt") else "（核心 2.x 不能分享網路）"
            put("sta", "ok", f"{w.get('ssid')}（{w.get('rssi')} dBm）{share}")
        else:
            put("sta", "warn", f"{w.get('target') or '未設定'} 沒連上（不影響開鎖，只影響 Telegram）")

        put("net", "ok" if res.get("net") else "bad",
            "可以連到 Telegram" if res.get("net") else
            "連不到 Telegram：驗證碼會送不出去（門鎖要連上有網路的熱點）")
        self.conn_time.config(text=f"每 5 秒自動更新・{time.strftime('%H:%M:%S')}", fg=GRAY)

    # ---------- 麥克風測試 ----------
    def _selected_mic(self):
        v = self.mic_var.get()
        if ":" in v and not v.startswith("（"):
            try:
                return int(v.split(":", 1)[0])
            except ValueError:
                pass
        return None

    def _mic_test(self):
        if getattr(self, "mic_testing", False):
            return
        self.mic_testing = True
        dev = self._selected_mic()
        self.mic_result.config(text="● 錄音中（3 秒）…請唸「我是本人，請幫我開門」", fg=RED)
        self._draw_meter(None)

        def work():
            try:
                info = voice_module.mic_test(3.0, dev)
                level, advice = voice_module.mic_advice(info)
            except Exception as e:
                info, level, advice = None, "bad", f"麥克風無法使用：{e}"

            def show():
                self.mic_testing = False
                try:
                    color = {"ok": GREEN, "warn": YELLOW, "bad": RED}[level]
                    detail = ""
                    if info:
                        detail = (f"\n說話音量 {info['level_db']:.0f} dB（-30～-12 最好）・"
                                  f"最大 {info['peak']:.2f}・破音 {info['clip'] * 100:.1f}%・"
                                  f"背景雜音比 {info['snr_db']:.0f} dB")
                    self.mic_result.config(text=advice + detail, fg=color)
                    self._draw_meter(info)
                except tk.TclError:
                    pass
            self.root.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _draw_meter(self, info):
        """音量條：灰＝太小、綠＝適中、黃＝偏大、紅＝破音；白線是這次的說話音量"""
        cv = self.mic_meter
        cv.delete("all")
        w = max(cv.winfo_width(), 300)
        lo, hi = -50.0, 0.0
        x = lambda db: (min(max(db, lo), hi) - lo) / (hi - lo) * (w - 2) + 1
        for a, b, c in ((-50, -32, "#3a3a44"), (-32, -12, "#1f6f4f"), (-12, -3, "#7a5a10"),
                        (-3, 0, "#7a2020")):
            cv.create_rectangle(x(a), 4, x(b), 18, fill=c, outline="")
        if info:
            cv.create_rectangle(x(lo), 4, x(info["level_db"]), 18, fill=GREEN if
                                -32 <= info["level_db"] <= -12 else YELLOW, outline="")
            cv.create_line(x(20 * np.log10(max(info["peak"], 1e-5))), 1,
                           x(20 * np.log10(max(info["peak"], 1e-5))), 21, fill=WHITE, width=2)

    def _open_sound_settings(self):
        try:
            subprocess.Popen(["control", "mmsys.cpl,,1"])      # 直接開「錄製」分頁
        except Exception:
            try:
                os.startfile("ms-settings:sound")
            except Exception as e:
                messagebox.showinfo("錄音設定", f"請手動開啟：設定 → 系統 → 音效 → 輸入（{e}）")

    def _test_telegram(self):
        token = self.tg_token_var.get().strip()
        if not token:
            self.tg_status.config(text="請先貼上 Bot Token", fg=RED)
            return
        self.tg_status.config(text="測試中…", fg=GRAY)

        def work():
            ok, msg = telegram_module.test_token(token)
            n = len(telegram_module.load_bindings())
            text = (f"✅ 機器人 {msg} 可以使用，已綁定 {n} 人（記得按「儲存設定」）"
                    if ok else f"❌ {msg}")
            self.root.after(0, lambda: self._safe_config(self.tg_status, text=text,
                                                          fg=GREEN if ok else RED))
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _safe_config(widget, **kw):
        try:
            widget.config(**kw)
        except tk.TclError:
            pass

    def _connect_lock_wifi(self):
        """一鍵把這台電腦連到門鎖 WiFi"""
        if not wifi_module.supported():
            messagebox.showinfo("門鎖 WiFi", f"請手動把電腦連到 WiFi「{wifi_module.LOCK_SSID}」"
                                           f"（密碼 {wifi_module.LOCK_PASS}）")
            return
        if not messagebox.askyesno(
                "電腦連到門鎖 WiFi",
                f"要把這台電腦的 WiFi 切到「{wifi_module.LOCK_SSID}」嗎？\n\n"
                f"切過去之後，電腦的網路要靠門鎖分享（門鎖要先連上有網路的熱點），"
                f"否則 Telegram 驗證碼會送不出去。"):
            return
        self.lock_status_label.config(text=f"連線到 {wifi_module.LOCK_SSID} 中…（約 10 秒）",
                                      fg=YELLOW)

        def work():
            ok, msg = wifi_module.connect_lock_wifi()

            def show():
                self._safe_config(self.lock_status_label, text=msg, fg=GREEN if ok else RED)
                if ok:
                    self.root.after(800, self._refresh_lock_status)
            self.root.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _switch_wifi(self):
        ssid, pw = self.ssid_var.get().strip(), self.wpass_var.get()
        if not ssid or len(ssid.encode("utf-8")) > 32:
            messagebox.showwarning("設定熱點", "請輸入熱點名稱（最長 32 個字元）")
            return
        if pw and not 8 <= len(pw) <= 63:
            messagebox.showwarning("設定熱點", "密碼要 8～63 個字元（沒有密碼就留空）")
            return
        if not messagebox.askyesno(
                "設定熱點",
                f"要讓門鎖連「{ssid}」上網嗎？\n\n"
                f"1. 開鎖不需要這個熱點，電腦連門鎖 WiFi「{wifi_module.LOCK_SSID}」就能用\n"
                f"2. 設定後，連在門鎖 WiFi 的電腦可以透過門鎖上網（Telegram 用）\n"
                f"3. 名稱或密碼打錯也沒關係，門鎖 WiFi 照常可以用"):
            return
        self._send_wifi(f"已通知門鎖連「{ssid}」，約 20 秒後按「重新檢查」看結果",
                        ssid=ssid, password=pw)

    def _wifi_off(self):
        if messagebox.askyesno("不連熱點", "門鎖不要連任何熱點、只用門鎖 WiFi 嗎？\n"
                                         "（Telegram 驗證碼就要靠電腦自己的網路）"):
            self._send_wifi("已設定門鎖不連熱點", off=1)

    def _send_wifi(self, ok_text, **params):
        self.lock_status_label.config(text="傳送中…", fg=GRAY)

        def work():
            try:
                lock_module._call("/wifi/set", **params)
                ok, text = True, ok_text
            except Exception as e:
                ok, text = False, f"設定失敗：{e}"

            def show():
                self._safe_config(self.lock_status_label, text=text, fg=YELLOW if ok else RED)
                if ok:
                    self.wpass_var.set("")
            self.root.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _test_unlock(self):
        threading.Thread(target=lambda: self._set_status(lock_module.unlock()[1]),
                         daemon=True).start()

    def _test_beep(self):
        threading.Thread(target=lambda: self._set_status(lock_module.alarm(2)[1]),
                         daemon=True).start()

    def _save_settings(self):
        def parse(val):
            if val.startswith("（自動"):
                return None, ""
            try:
                idx, name = val.split(":", 1)
                return int(idx.strip()), name.strip()
            except Exception:
                return None, ""

        cam_idx, cam_name = parse(self.cam_var.get())
        mic_idx, mic_name = parse(self.mic_var.get())
        self.cfg.update({"camera_index": cam_idx, "camera_name": cam_name,
                         "mic_index": mic_idx, "mic_name": mic_name,
                         "telegram_token": self.tg_token_var.get().strip(),
                         "telegram_otp": bool(self.tg_otp_var.get()),
                         "auto_lock_wifi": bool(self.auto_wifi_var.get())})
        config_module.save_config(self.cfg)
        face_module.set_camera(cam_idx)
        voice_module.set_microphone(mic_idx, mic_name)
        self._set_status("設定已儲存")
        messagebox.showinfo("已儲存", "設定已儲存並立即套用")

    def _rebuild_cache(self):
        self._set_status("重建人臉快取中...")

        def work():
            self.known = face_module.load_known_people(force_rebuild=True)
            self._set_status(f"快取已重建（{len(self.known)} 位使用者）")
        threading.Thread(target=work, daemon=True).start()

    # ================= 驗證：指紋 → 人臉 → 聲音 =================
    def _start_verify(self, auto=False, first_scan=None):
        """auto=True：由自動待機觸發（first_scan 是待機時讀到的那次指紋結果）"""
        self.auto_run = auto and self.armed
        left = int(self.lock_until - time.time())
        if left > 0:
            if not self.auto_run:
                messagebox.showwarning("暫時鎖定", f"連續驗證失敗太多次，請 {left} 秒後再試")
            return
        if not self.ready:
            self._set_status("模型尚未載入完成，請稍候再試")
            return
        if not self.known:
            messagebox.showwarning("尚無使用者", "請先註冊使用者")
            return

        self.identified_user = None
        self.otp = None
        self._last_frame = None
        self.identified_voiceprint = None
        self.face_candidate = None
        self.face_pass_count = 0
        self.face_elapsed = 0
        self.home_cards = {}
        self._set_nav("home")
        self._clear_content()
        self._build_steps()

        self.who_label = tk.Label(self.content, text="", font=self.f_normal, bg=BG, fg=GREEN)
        self.who_label.pack()
        self.art = tk.Canvas(self.content, width=320, height=200, bg=BG, highlightthickness=0)
        self.display = tk.Label(self.content, bg=CARD)   # 攝影機畫面：人臉關才顯示
        self.hint = tk.Label(self.content, text="", font=self.f_big, bg=BG, fg=YELLOW)
        self.hint.pack(pady=10)
        self.action_frame = tk.Frame(self.content, bg=BG)
        self.action_frame.pack(pady=10)
        self._stage_fingerprint(first_scan)

    # --- 關卡1：指紋 ---
    def _show_art(self, kind):
        """關卡插圖（指紋、聲音）；人臉關改顯示攝影機畫面"""
        try:
            self.display.pack_forget()
            cv = self.art
            cv.delete("all")
            cx, cy = 160, 100
            for r, c in ((95, "#140b06"), (75, "#1d0f07"), (58, theme.ORANGE_DARK)):
                cv.create_oval(cx - r, cy - r, cx + r, cy + r, fill=c, outline="")
            theme.round_rect(cv, cx - 48, cy - 48, cx + 48, cy + 48, r=20, fill=CARD,
                             outline=ORANGE, width=2)
            theme.draw_icon(cv, kind, cx, cy, 24, ORANGE, width=3)
            if not cv.winfo_ismapped():
                cv.pack(before=self.hint, pady=(6, 0))
        except (tk.TclError, AttributeError):
            pass

    def _show_camera(self):
        try:
            self.art.pack_forget()
            if not self.display.winfo_ismapped():
                self.display.pack(before=self.hint, pady=10)
        except (tk.TclError, AttributeError):
            pass

    def _stage_fingerprint(self, first_scan=None):
        self.stage = "fingerprint"
        self._show_art("finger")
        self._clear_frame(self.action_frame)
        self._update_step("fingerprint", "doing")
        self.hint.config(text="👆 請將手指放在指紋感測器上", fg=YELLOW)
        self._set_status("等待指紋...")
        self.finger_fails = 0
        self.finger_start = time.time()
        self.finger_pause_until = 0
        self._poll_busy = False
        face_module.preopen_camera()      # 趁按指紋時先把攝影機打開
        if first_scan is not None:        # 待機時已經讀到指紋：直接用這次的結果
            self._finger_result(first_scan)
        if self.stage == "fingerprint":
            self._finger_poll()

    def _finger_poll(self):
        if self.stage != "fingerprint":
            return
        if time.time() - self.finger_start > FINGER_TIMEOUT_SEC:
            self._update_step("fingerprint", "fail")
            self._verify_failed("指紋驗證逾時")
            return
        if not self._poll_busy and time.time() >= self.finger_pause_until:
            self._poll_busy = True

            def work():
                r = finger_module.scan()
                self.root.after(0, lambda: self._finger_result(r))
            threading.Thread(target=work, daemon=True).start()
        self.root.after(FINGER_POLL_MS, self._finger_poll)

    def _finger_result(self, r):
        self._poll_busy = False
        if self.stage != "fingerprint":
            return
        res = r.get("result")
        if res == "match":
            pid = finger_module.person_of(r.get("id"))
            if pid is None:
                self._finger_fail_once(f"指紋編號 {r.get('id')} 尚未綁定使用者")
                return
            self.stage = "fingerprint_done"
            self.identified_user = pid
            # 指紋一通過就在背景送出 Telegram 驗證碼（人臉那幾秒剛好讓訊息送到）
            # 有綁定 Telegram 的人：一定要驗證碼；沒綁定的人：用固定暗號
            self.otp = telegram_module.OTP(pid) if telegram_module.otp_required(pid) else None
            name = self._name(pid)
            self._update_step("fingerprint", "pass")
            self.who_label.config(text=f"已識別身份：{name}")
            self.hint.config(text=f"指紋通過 ✓　{name}", fg=GREEN)
            self._set_status(f"指紋辨識為 {name}（信心 {r.get('confidence')}），進入人臉確認...")
            self.root.after(STAGE_DELAY_MS, self._stage_face_start)
        elif res == "no_match":
            self._finger_fail_once("指紋不符")
        elif res in ("bad_image", "read_error", "search_error"):
            self.hint.config(text="讀取不清楚：手指放平、蓋滿感測器、稍微用力", fg=YELLOW)
            self.finger_pause_until = time.time() + 0.3
        elif res == "lift":
            pass                          # ESP32 在等手指移開，保留原本的提示
        elif res in ("offline", "no_sensor"):
            self._finger_unavailable("連不到指紋裝置" if res == "offline"
                                     else "ESP32 找不到指紋模組")

    def _finger_fail_once(self, msg):
        self.finger_fails += 1
        if self.finger_fails >= FINGER_MAX_FAILS:
            self._update_step("fingerprint", "fail")
            self._verify_failed(f"{msg}（已失敗 {FINGER_MAX_FAILS} 次）")
            return
        self.hint.config(text=f"✗ {msg}，請移開後再試（{self.finger_fails}/{FINGER_MAX_FAILS}）",
                         fg=RED)
        self._buzz(WRONG_FINGER_BEEPS)
        # ESP32 會等手指移開才比對下一次，所以只要短暫停一下讓使用者看到訊息
        self.finger_pause_until = time.time() + 0.5

    def _finger_unavailable(self, msg):
        if self.auto_run and self.armed:  # 待機模式：回待機畫面，那裡會自動重試
            self._show_standby(warn=msg)
            return
        self.stage = "fingerprint_wait"
        self._update_step("fingerprint", "fail")
        self.hint.config(text=msg, fg=RED)
        self._clear_frame(self.action_frame)
        self._small_button(self.action_frame, "🔁 重試", self._stage_fingerprint)
        self._small_button(self.action_frame, "⏭ 略過指紋（測試用）", self._skip_fingerprint)
        self._small_button(self.action_frame, "返回主選單", self._show_menu)

    def _skip_fingerprint(self):
        self._clear_frame(self.action_frame)
        self._update_step("fingerprint", "skip")
        self.hint.config(text="已略過指紋，改由人臉辨識身份", fg=GRAY)
        self.root.after(STAGE_DELAY_MS, self._stage_face_start)

    # --- 關卡2：人臉 ---
    def _stage_face_start(self):
        self.stage = "face"
        self._show_camera()
        self._update_step("face", "doing")
        self.hint.config(text="正在開啟攝影機...", fg=YELLOW)
        self.root.update()
        try:
            face_module.init_detector()
            cam = face_module.get_camera()
            if cam is None or not face_module.open_camera(cam):
                self.hint.config(text="找不到可用的攝影機\n請到系統設定選擇", fg=RED)
                self._result_footer(False, self.action_frame)
                return
        except Exception as e:
            traceback.print_exc()
            self.hint.config(text=f"攝影機錯誤：{e}", fg=RED)
            self._result_footer(False, self.action_frame)
            return
        self.hint.config(text="請正對鏡頭", fg=YELLOW)
        self.face_start = time.time()
        self._face_loop()

    def _face_loop(self):
        if self.stage != "face":
            return
        try:
            frame, result = face_module.process_frame(self.known)
            if frame is not None:
                self._last_frame = frame
                frame = cv2.resize(frame, (480, 360))
                img = ImageTk.PhotoImage(Image.fromarray(
                    cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
                self.display.config(image=img)
                self.display.image = img

                if result and result["is_known"]:
                    who = result["person"]
                    self.face_score = result.get("score", 0.0)
                    self.face_masked = result.get("masked", False)
                    if self.identified_user and who != self.identified_user:
                        self.face_pass_count = 0
                        self.hint.config(text="人臉與指紋身份不符", fg=RED)
                    else:
                        if who == self.face_candidate:
                            self.face_pass_count += 1
                        else:
                            self.face_candidate = who
                            self.face_pass_count = 1
                        self.hint.config(
                            text=f"辨識中：{self._name(who)}　"
                                 f"{self.face_pass_count}/{FACE_PASS_FRAMES}", fg=GREEN)
                        if self.face_pass_count >= FACE_PASS_FRAMES:
                            self._face_passed(who)
                            return
                else:
                    self.face_pass_count = max(0, self.face_pass_count - 1)
                    if self.face_pass_count == 0:
                        self.face_candidate = None
                        tip = (result or {}).get("msg") or "請正對鏡頭"
                        self.hint.config(text=tip, fg=YELLOW)
        except Exception:
            traceback.print_exc()

        if time.time() - self.face_start > FACE_TIMEOUT_SEC:
            self._update_step("face", "fail")
            self._verify_failed("人臉辨識逾時或與指紋身份不符")
            return
        self.root.after(15, self._face_loop)

    def _face_passed(self, who):
        masked = getattr(self, "face_masked", False)
        th = face_module.FACE_MASK_THRESHOLD if masked else face_module.FACE_THRESHOLD
        print(f"[人臉] {who} 分數 {getattr(self, 'face_score', 0):.3f}"
              f"（門檻 {th:.2f}）{'　口罩模式' if masked else ''}")
        self.stage = "voice"
        face_module.close_camera()
        self.identified_user = who
        self.identified_voiceprint = voice_module.load_voiceprint(who)
        name = self._name(who)
        self._update_step("face", "pass")
        self.display.config(image="")
        self.who_label.config(text=f"已識別身份：{name}")
        self.hint.config(text=f"人臉通過 ✓　{name}" + ("（口罩模式）" if masked else ""),
                         fg=GREEN)
        self._set_status(f"人臉確認為 {name}，進入聲音驗證...")

        if self.identified_voiceprint is None:
            self.root.after(800,
                lambda: self._verify_failed(f"{name} 尚未註冊聲紋，無法完成驗證"))
            return
        self.root.after(STAGE_DELAY_MS, self._stage_voice_start)

    # --- 關卡3：聲音 ---
    def _stage_voice_start(self):
        self._show_art("mic")
        self.voice_retry = 0
        self.voice_quality_retry = 0
        self._update_step("voice", "doing")
        self.voice_token = getattr(self, "voice_token", 0) + 1
        if self.otp is not None:
            self._otp_wait(time.time())
            return
        self.hint.config(text=f"準備說：「{voice_module.VERIFY_PHRASE}」", fg=YELLOW)
        self._clear_frame(self.action_frame)
        self.voice_token = getattr(self, "voice_token", 0) + 1
        tok = self.voice_token
        self.root.after(VOICE_AUTO_DELAY_MS, lambda: self._voice_auto(tok))

    def _otp_wait(self, t0):
        """驗證碼模式：確認 Telegram 已送達，再請使用者唸"""
        if self.stage != "voice":
            return
        st = self.otp.state
        if st == "sending":
            if time.time() - t0 > 12:
                self._verify_failed("驗證碼送不出去：Telegram 沒有回應（網路太慢？）")
                return
            self.hint.config(text="📨 正在傳送驗證碼到你的 Telegram…", fg=YELLOW)
            self.root.after(200, lambda: self._otp_wait(t0))
            return
        if st == "failed":
            self._verify_failed(f"驗證碼送不出去：{self.otp.error}")
            return
        # 自動開始錄音（倒數期間也可以直接按按鈕）
        self._voice_countdown(f"📨 驗證碼已傳到 Telegram\n"
                              f"請唸：「{voice_module.CODE_PHRASE}」＋ 4 位數字",
                              YELLOW, OTP_AUTO_SEC, "🎤 立即開始錄音", "開始錄音")

    def _voice_auto(self, tok):
        """自動開始錄音（不用按按鈕）"""
        if self.stage == "voice" and tok == self.voice_token:
            self._do_voice()

    def _show_voice_button(self, text):
        self._clear_frame(self.action_frame)
        style_button(tk.Button(self.action_frame, text=text, font=self.f_normal, bg=ORANGE,
                               fg=WHITE, command=self._do_voice)).pack(ipadx=20, ipady=8)

    def _voice_retry_countdown(self, prefix, color):
        """失敗後倒數自動重錄；也可以直接按按鈕"""
        self._voice_countdown(prefix, color, VOICE_RETRY_SEC, "🎤 立即重錄", "重錄")

    def _voice_countdown(self, prefix, color, sec, btn_text, verb):
        """倒數 sec 秒後自動錄音；也可以直接按按鈕"""
        self.voice_token += 1
        tok = self.voice_token
        self._show_voice_button(btn_text)

        def tick(n):
            if self.stage != "voice" or tok != self.voice_token:
                return
            if n <= 0:
                self._do_voice()
                return
            self.hint.config(text=f"{prefix}\n{n} 秒後自動{verb}…", fg=color)
            self.root.after(1000, lambda: tick(n - 1))
        tick(sec)

    def _do_voice(self):
        if self.stage != "voice":
            return
        self.voice_token += 1             # 取消倒數
        self._clear_frame(self.action_frame)
        otp = self.otp
        if otp is not None and not otp.valid():
            self._verify_failed("驗證碼已過期（60 秒），請重新驗證")
            return
        if otp is not None:
            self.hint.config(text=f"🎤 請面向螢幕中央說：「{voice_module.CODE_PHRASE}」＋ 4 位數字",
                             fg=GREEN)
        else:
            self.hint.config(text=f"🎤 請說：「{voice_module.VERIFY_PHRASE}」", fg=GREEN)
        self.last_voice_audio = None
        _beep()

        def worker():
            try:
                time.sleep(0.2)               # 等提示音結束，避免錄進去
                if otp is not None:
                    audio = voice_module.record_audio(voice_module.CODE_RECORD_SECONDS,
                                                      silence=voice_module.CODE_SILENCE)
                else:
                    audio = voice_module.record_audio()
                self.last_voice_audio = audio
                self.root.after(0, lambda: self.hint.config(text="辨識中…", fg=YELLOW))
                r = voice_module.verify_once(audio, self.identified_voiceprint,
                                             code=otp.code if otp is not None else None,
                                             pid=self.identified_user)
            except voice_module.MicError as e:
                # 麥克風的問題不算聲紋失敗
                r = {"passed": False, "similarity": 0.0, "quality": True,
                     "reason": f"{e}，請檢查麥克風或到系統設定重新選擇"}
            except Exception as e:
                traceback.print_exc()
                r = {"passed": False, "similarity": 0.0, "reason": f"錄音錯誤：{e}"}
            self.root.after(0, lambda: self._voice_result(r))
        threading.Thread(target=worker, daemon=True).start()

    def _voice_result(self, r):
        if self.stage != "voice":
            return
        if r["passed"]:
            if self.otp is not None:
                self.otp.used = True          # 驗證碼只能用一次
            self._update_step("voice", "pass")
            self.hint.config(text=f"聲音通過 ✓（相似度 {r['similarity']:.2f}）", fg=GREEN)
            # 自適應學習：三關都過，把這次錄音加入樣本
            pid, audio = self.identified_user, self.last_voice_audio
            if pid and audio is not None:
                threading.Thread(target=voice_module.add_adaptive_sample,
                                 args=(pid, audio, r), daemon=True).start()
            self.root.after(STAGE_DELAY_MS, self._all_passed)
            return
        # 錄音品質問題（太短、太吵、沒聲音）：提示重錄，不算失敗（最多 4 次）
        if r.get("quality") and self.voice_quality_retry < 4:
            self.voice_quality_retry += 1
            self._voice_retry_countdown(f"⚠ {r['reason']}（這次不算失敗）", YELLOW)
            return
        self.voice_retry += 1
        if self.voice_retry < 3:
            self._buzz(WRONG_FINGER_BEEPS)    # 這次沒過、還能再試：嗶嗶 2 聲（跟按錯指紋一樣）
            self._voice_retry_countdown(f"✗ {r['reason']}（{self.voice_retry}/3）", RED)
        else:
            self._update_step("voice", "fail")
            self._verify_failed("聲音關失敗")

    # ================= 結果 =================
    def _all_passed(self):
        self.fail_streak = 0
        self.round_fails = 0
        self.lock_count = 0
        self.stage = "result"
        name = self._name(self.identified_user)
        self._clear_content()
        self.result_icon = tk.Label(self.content, text="⏳", font=("Arial", 80),
                                    bg=BG, fg=YELLOW)
        self.result_icon.pack(pady=20)
        self.result_title = tk.Label(self.content, text="驗證成功，開鎖中...",
                                     font=self.f_title, bg=BG, fg=YELLOW)
        self.result_title.pack()
        tk.Label(self.content, text=f"歡迎，{name}", font=self.f_big,
                 bg=BG, fg=WHITE).pack(pady=10)
        self.result_msg = tk.Label(self.content, text="", font=self.f_normal,
                                   bg=BG, fg=YELLOW)
        self.result_msg.pack()
        self._add_event(f"{name}　開鎖", True)
        self._result_footer(True)

        def work():
            ok, msg = lock_module.unlock()
            self.root.after(0, lambda: self._show_unlock_result(ok, msg, name))
        threading.Thread(target=work, daemon=True).start()

    def _show_unlock_result(self, ok, msg, name):
        try:
            if ok:
                self.result_icon.config(text="🔓", fg=GREEN)
                self.result_title.config(text="驗證成功　開鎖！", fg=GREEN)
                self.result_msg.config(text="")
            else:
                self.result_icon.config(text="⚠️", fg=YELLOW)
                self.result_title.config(text="驗證成功，但開鎖失敗", fg=YELLOW)
                self.result_msg.config(text=msg)
        except tk.TclError:
            pass
        self._set_status(f"{name}　{msg}")

    def _take_snapshot(self, prev_stage):
        """失敗通知用的照片：人臉關用最後一幀；指紋關時攝影機已經在背景開好，直接拍一張"""
        try:
            if getattr(self, "_last_frame", None) is not None:   # 走過人臉關：用最後一幀
                return _jpg(self._last_frame)
            frame = face_module.read_frame()
            if frame is not None:
                return _jpg(cv2.flip(frame, 1))
        except Exception:
            traceback.print_exc()
        return None

    def _buzz(self, times):
        """叫 ESP32 的蜂鳴器響 times 聲（背景送出，不會卡畫面）。
        ESP32 剛好在忙（例如正在讀指紋）送不到的話，0.6 秒後再試一次"""
        def work():
            for attempt in range(2):
                ok, msg = lock_module.alarm(times)
                print(f"[蜂鳴器] 響 {times} 聲：{'OK' if ok else '沒有響，' + msg}")
                if ok:
                    return
                time.sleep(0.6)
        threading.Thread(target=work, daemon=True).start()

    def _verify_failed(self, reason):
        prev_stage = self.stage
        self.stage = "result"
        snapshot = self._take_snapshot(prev_stage)
        face_module.close_camera()
        if self.otp is not None:
            self.otp.used = True              # 失敗後這組驗證碼作廢
        self._clear_content()
        tk.Label(self.content, text="🔒", font=("Arial", 80), bg=BG, fg=RED).pack(pady=20)
        tk.Label(self.content, text="驗證失敗", font=self.f_title, bg=BG, fg=RED).pack()
        tk.Label(self.content, text=reason, font=self.f_big, bg=BG, fg=WHITE).pack(pady=10)
        # 沒人操作造成的逾時、資料不完整、網路問題不算「嘗試失敗」
        counted = (reason != "指紋驗證逾時" and "尚未" not in reason
                   and "送不出去" not in reason)
        alarm = False
        if counted:
            self.fail_streak += 1
            self.round_fails += 1
            # 以前：暫停過一次之後，每次失敗都直接警報（「嗶 3 聲」永遠不會出現）
            # 現在：每一輪都要失敗 3 次才警報；暫停時間照樣一次比一次長（60→120→240…秒）
            if self.round_fails >= LOCKOUT_AFTER and time.time() >= self.lock_until:
                alarm = True
                sec = min(600, LOCKOUT_SEC * 2 ** self.lock_count)
                self.lock_count += 1
                self.round_fails = 0
                self.lock_until = time.time() + sec
                tk.Label(self.content, text=f"連續失敗 {self.fail_streak} 次，暫停驗證 {sec} 秒",
                         font=self.f_normal, bg=BG, fg=YELLOW).pack()
            # 每次失敗都響：一般失敗嗶 3 聲，連續失敗 3 次（暫停驗證）長警報
            self._buzz(ALARM_BEEPS if alarm else FAIL_BEEPS)
            telegram_module.notify_failure(reason, self.fail_streak, snapshot, alarm)
        self._set_status("驗證失敗，保持上鎖")
        who = self._name(self.identified_user) if self.identified_user else "未知"
        if reason != "指紋驗證逾時":
            self._add_event(f"{who}　{reason}", False)
        self._result_footer(False)


    # ================= 自動待機（保全模式） =================
    def _arm(self):
        """首頁中間的電源鍵：進入自動待機"""
        if not self.ready:
            self._set_status("模型尚未載入完成，請稍候再試")
            return
        if not self.known:
            messagebox.showwarning("尚無使用者", "請先註冊使用者")
            return
        self.armed = True
        print("[待機] 進入自動待機")
        self._show_standby()

    def _disarm(self):
        if not self.armed:
            return
        self.armed = False
        self.auto_run = False
        self.auto_token += 1              # 停掉待機的輪詢、動畫、倒數
        print("[待機] 結束自動待機")
        self._set_status("已結束自動待機")

    def _end_standby(self):
        self._disarm()
        self._show_menu()

    def _add_event(self, text, ok):
        self.events.insert(0, (time.strftime("%H:%M"), text, ok))
        del self.events[MAX_EVENTS:]

    def _result_footer(self, ok, parent=None):
        """結果畫面下方：自動待機時倒數回到待機，平常是「返回主選單」"""
        parent = parent or self.content
        if not (self.auto_run and self.armed):
            self._back_button(parent)
            return
        tok = self.auto_token
        sec = AUTO_BACK_OK_SEC if ok else AUTO_BACK_FAIL_SEC
        lbl = tk.Label(parent, text="", font=self.f_normal, bg=BG, fg=GRAY)
        lbl.pack(pady=(16, 4))
        style_button(tk.Button(parent, text="立即回到待機", font=self.f_normal, bg=ACCENT,
                               fg=WHITE, command=lambda: self._auto_back(tok))).pack(
            ipadx=14, ipady=5)

        def tick(n):
            if tok != self.auto_token or not self.armed:
                return
            if n <= 0:
                self._auto_back(tok)
                return
            try:
                lbl.config(text=f"{n} 秒後回到待機，下一位可以直接按指紋")
            except tk.TclError:
                return
            self.root.after(1000, lambda: tick(n - 1))
        tick(sec)

    def _auto_back(self, tok):
        if tok == self.auto_token and self.armed:
            self._show_standby()

    def _show_standby(self, warn=None):
        self.stage = "standby"
        self.auto_run = False
        self.auto_token += 1
        tok = self.auto_token
        self.home_cards = {}
        self.enroll_page = None
        self._set_nav("home")
        self._clear_content()
        c = self.content

        self.sb_canvas = tk.Canvas(c, width=400, height=250, bg=BG, highlightthickness=0)
        self.sb_canvas.pack(pady=(0, 0))
        cx, cy = 200, 128
        theme.draw_shield(self.sb_canvas, cx, cy - 6, 70, icon="power")
        self.sb_rings = [self.sb_canvas.create_oval(cx, cy, cx, cy, outline=GREEN, width=2)
                         for _ in range(2)]          # 畫在盾牌後面才看得到

        tk.Label(c, text="● 自動待機中", font=self.f_big, bg=BG, fg=GREEN).pack()
        self.sb_hint = tk.Label(c, text="", font=self.f_big, bg=BG, fg=YELLOW)
        self.sb_hint.pack(pady=(4, 0))
        self.sb_clock = tk.Label(c, text="", font=self.f_hero, bg=BG, fg=WHITE)
        self.sb_clock.pack(pady=(2, 0))

        ev = tk.Frame(c, bg=BG)
        ev.pack(pady=(4, 0))
        if self.events:
            tk.Label(ev, text="最近紀錄", font=self.f_small, bg=BG, fg=GRAY).pack()
            for t, text, ok in self.events[:3]:
                tk.Label(ev, text=f"{t}　{'✓' if ok else '✕'}　{text}", font=self.f_small, bg=BG,
                         fg=GREEN if ok else RED).pack()

        bar = tk.Frame(c, bg=BG)
        bar.pack(pady=(10, 0))
        style_button(tk.Button(bar, text="⏻  結束待機", font=self.f_normal, bg=ACCENT, fg=WHITE,
                               command=self._end_standby)).pack(side="left", ipadx=14, ipady=4)
        tk.Label(bar, text="　點上方導覽列也會結束待機", font=self.f_small, bg=BG,
                 fg=GRAY).pack(side="left")

        self.sb_warn = warn
        self.sb_warn_until = time.time() + 4 if warn else 0
        self._standby_hint()
        self._set_status(f"自動待機中　{self.lock_txt}")
        if STANDBY_CAMERA_ON:
            face_module.preopen_camera()
        else:
            face_module.close_camera()
        self._poll_busy = False
        self.sb_ignore_until = time.time() + 1.0     # 剛回到待機，先等上一個人的手指移開
        self._standby_poll(tok)
        self._standby_anim(tok, 0)
        self._standby_clock(tok)

    def _standby_hint(self):
        try:
            left = int(self.lock_until - time.time())
            if left > 0:
                self.sb_hint.config(text=f"⚠ 連續驗證失敗，暫停 {left} 秒", fg=RED)
            elif self.sb_warn and time.time() < self.sb_warn_until:
                self.sb_hint.config(text=f"⚠ {self.sb_warn}，自動重試中…", fg=RED)
            else:
                self.sb_hint.config(text="👆 請將手指放在指紋感測器上", fg=YELLOW)
        except (tk.TclError, AttributeError):
            pass

    def _standby_alive(self, tok):
        return tok == self.auto_token and self.armed and self.stage == "standby"

    def _standby_poll(self, tok):
        if not self._standby_alive(tok):
            return
        self._standby_hint()
        if not self._poll_busy and time.time() >= self.sb_ignore_until:
            self._poll_busy = True

            def work():
                r = finger_module.scan()
                self.root.after(0, lambda: self._standby_result(r, tok))
            threading.Thread(target=work, daemon=True).start()
        self.root.after(FINGER_POLL_MS, lambda: self._standby_poll(tok))

    def _standby_result(self, r, tok):
        self._poll_busy = False
        if not self._standby_alive(tok):
            return
        res = r.get("result")
        if res in ("offline", "no_sensor"):
            self.sb_warn = ("連不到指紋裝置（確認門鎖電源、電腦連到門鎖 WiFi）" if res == "offline"
                            else "ESP32 找不到指紋模組")
            self.sb_warn_until = time.time() + 4
            self.sb_ignore_until = time.time() + 2       # 連不到時慢一點重試
            return
        if res not in ("match", "no_match", "bad_image", "read_error", "search_error"):
            return                                       # 沒人按（no_finger／busy／lift／retry）
        if self.lock_until > time.time():
            return                                       # 鎖定中：讀到也不處理
        print(f"[待機] 偵測到手指（{res}），開始驗證")
        self._start_verify(auto=True, first_scan=r)

    def _standby_anim(self, tok, k):
        """盾牌外圍的綠色光圈慢慢擴散，表示系統在待命"""
        if not self._standby_alive(tok):
            return
        try:
            cx, cy = 200, 122
            for i, ring in enumerate(self.sb_rings):
                p = ((k + i * 30) % 60) / 60.0
                r = 82 + p * 40
                color = GREEN if p < 0.5 else ("#1f6f4f" if p < 0.8 else "#123d2c")
                self.sb_canvas.coords(ring, cx - r, cy - r, cx + r, cy + r)
                self.sb_canvas.itemconfig(ring, outline=color)
        except tk.TclError:
            return
        self.root.after(60, lambda: self._standby_anim(tok, k + 1))

    def _standby_clock(self, tok):
        if not self._standby_alive(tok):
            return
        try:
            self.sb_clock.config(text=time.strftime("%H:%M:%S"))
        except tk.TclError:
            return
        self.root.after(1000, lambda: self._standby_clock(tok))

def _jpg(frame):
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return buf.tobytes() if ok else None


def _beep():
    """開始錄音的提示音（Windows）"""
    try:
        import winsound
        threading.Thread(target=winsound.Beep, args=(1200, 120), daemon=True).start()
    except Exception:
        pass


def _on_close(root, app):
    try:
        if app.enroll_page is not None:
            app.enroll_page.abort()      # 註冊到一半被關掉：刪除不完整的資料
    except Exception:
        traceback.print_exc()
    face_module.close_camera()
    root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = SmartLockApp(root)
    root.protocol("WM_DELETE_WINDOW", lambda: _on_close(root, app))
    root.mainloop()
