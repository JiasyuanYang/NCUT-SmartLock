"""
註冊頁面（全部在主視窗內完成）

流程：① 基本資料 → ② 指紋 → ③ 人臉 → ④ 聲紋 → ⑤ 完成
另有「補登指紋」模式：只跑指紋步驟，幫既有使用者增加手指（取消時不影響原本資料）

指紋採 iPhone 式多次採集：
  一隻手指登錄 3 個部位（中央、偏上、偏側），每個部位按 2 次，最後再按 1 次確認
  → 3 個樣本都對應同一位使用者，比對時任一樣本符合即通過，按偏了也認得
"""
import math
import time
import threading
import traceback
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox

import cv2
from PIL import Image, ImageTk

try:
    from modules import (face_module, voice_module, finger_module,
                         user_module, enroll_module)
except ImportError:
    import face_module
    import voice_module
    import finger_module
    import user_module
    import enroll_module

# ========== 顏色（集中在 modules/theme.py） ==========
try:
    from modules.theme import (BG, CARD, ACCENT, GREEN, RED, YELLOW, GRAY, WHITE, BORDER, style_button)
except ImportError:
    from theme import (BG, CARD, ACCENT, GREEN, RED, YELLOW, GRAY, WHITE, BORDER, style_button)
RIDGE_IDLE = "#2a2a33"
RIDGE_TARGET = "#7a3510"

POLL_MS = 120             # 多久向 ESP32 問一次註冊進度（原本 250，畫面反應較慢）
AUTO_RETRY_SEC = 2        # 失敗後幾秒自動重新採集
AUTO_RETRY_MAX = 5        # 連續自動重試幾次後停下來，等使用者按「重試」
FINGER_NEXT_SEC = 3       # 指紋完成後幾秒自動進入人臉（補登模式：自動完成）
VOICE_AUTO_SEC = 2        # 每一句顯示後幾秒自動開始錄音（先看一下句子）
VERIFY_MAX_FAILS = 3

# （部位名稱, 主要指示, 補充說明）
FINGER_ROUNDS = [
    ("中央", "請將手指「正中央」平貼在感測器上", "手指放平，稍微用力壓"),
    # 原本是按「指尖」：指尖面積小又是弧面，感測器抓不到足夠紋路，成功率很低。
    # 改成只比中央偏一點，仍然是整個指腹平貼，一樣能涵蓋平常按歪的情況。
    ("偏上", "手指往「下」退一點點（約半個指甲）", "還是整個指腹平貼、蓋滿感測器，不要只用指尖"),
    ("偏側", "手指稍微往「左或右」偏一點", "一樣平貼蓋滿，不用翻轉手指"),
]
PRESSES = len(FINGER_ROUNDS) * 2
WEAK_TIP = "讀到的紋路太少：整個指腹平貼、蓋滿玻璃、稍微用力（手太乾可以哈口氣）"


def _beep():
    """開始錄音的提示音（Windows）"""
    try:
        import winsound
        threading.Thread(target=winsound.Beep, args=(1200, 120), daemon=True).start()
    except Exception:
        pass


# ========== 指紋圖示（越按越多紋路亮起） ==========
class FingerArt:
    """3 個區域：0=中央（內圈＋下緣）、1=偏上（上緣）、2=側邊（左右）"""

    def __init__(self, parent):
        self.canvas = tk.Canvas(parent, width=240, height=300, bg=BG, highlightthickness=0)
        c = self.canvas
        cx, cy = 120, 152
        c.create_oval(cx - 104, cy - 140, cx + 104, cy + 140, outline=BORDER, width=2)
        self.zones = {0: [], 1: [], 2: []}
        bottom_arcs = []
        for i in range(11):
            rx, ry = 10 + i * 8.6, 14 + i * 11.6
            box = (cx - rx, cy - ry, cx + rx, cy + ry)
            if i < 6:
                self.zones[0].append(c.create_oval(*box, outline=RIDGE_IDLE, width=3))
            else:
                kw = dict(style="arc", outline=RIDGE_IDLE, width=3)
                self.zones[1].append(c.create_arc(*box, start=40, extent=100, **kw))
                self.zones[2].append(c.create_arc(*box, start=145, extent=80, **kw))
                self.zones[2].append(c.create_arc(*box, start=315, extent=80, **kw))
                bottom_arcs.append(c.create_arc(*box, start=230, extent=80, **kw))
        self.zones[0].extend(bottom_arcs)
        self.progress = 0
        self.target = 0
        self.render()

    def reset(self):
        self.progress = 0
        self.target = 0
        self.render()

    def set_progress(self, presses, target=None):
        self.progress = presses
        self.target = target
        self.render()

    def render(self):
        for z, items in self.zones.items():
            done = min(max(self.progress - 2 * z, 0), 2)
            k = math.ceil(len(items) * done / 2)
            for i, item in enumerate(items):
                if i < k:
                    color = GREEN
                elif z == self.target:
                    color = RIDGE_TARGET
                else:
                    color = RIDGE_IDLE
                self.canvas.itemconfig(item, outline=color)


# ========== 簡易進度條 ==========
class Bar:
    def __init__(self, parent, width=520, height=10):
        self.w = width
        self.canvas = tk.Canvas(parent, width=width, height=height, bg=CARD,
                                highlightthickness=0)
        self.fill = self.canvas.create_rectangle(0, 0, 0, height, fill=RED, width=0)
        self.h = height

    def set(self, frac, color=RED):
        frac = min(max(frac, 0), 1)
        self.canvas.coords(self.fill, 0, 0, self.w * frac, self.h)
        self.canvas.itemconfig(self.fill, fill=color)


# ========== 註冊頁 ==========
class EnrollPage:
    STEPS = ["基本資料", "指紋", "人臉", "聲紋", "完成"]

    def __init__(self, app, add_finger_to=None, on_exit=None, voice_for=None,
                 voice_replace=False):
        """add_finger_to：既有使用者編號 → 補登指紋模式
        voice_for：既有使用者編號 → 補錄聲音模式（voice_replace=True 則取代原本的錄音）
        on_exit：結束或取消後要回到哪個畫面（預設主選單）"""
        self.app = app
        self.root = app.root
        self.mode = "voice" if voice_for else "add_finger" if add_finger_to else "new"
        self.voice_replace = voice_replace
        self.v_prefix = "n" if voice_for else "v"     # 補錄先存暫存檔，完成才採用
        add_finger_to = add_finger_to or voice_for
        self.on_exit = on_exit or app._show_menu
        self.f_title = app.f_title
        self.f_big = app.f_big
        self.f_normal = app.f_normal
        self.f_small = tkfont.Font(family="Microsoft JhengHei", size=11)

        self.alive = True
        self.phase = "info"
        self.token = 0            # 每換一個階段 +1，丟棄過期的背景回應
        self._busy = False

        self.pid = add_finger_to
        self.name = user_module.get_display_name(add_finger_to) if add_finger_to else ""
        self.cam_index = None
        self.device = {"finger": None, "cam": None, "mic": None}

        self.session_fids = []    # 這次註冊寫進 AS608 的所有編號（取消時刪除）
        self.cur_fids = []        # 目前這隻手指的編號
        self.finger_count = 0
        self.finger_skipped = False
        self.finger_conf = None

        self.face = None
        self.face_saved = 0
        self.v_idx = 0
        self.voice_score = None
        self.auto_fails = 0       # 連續自動重試次數（成功一步就歸零）

    # ---------- 共用工具 ----------
    def _ui(self, fn):
        """背景執行緒 → 主執行緒更新畫面（頁面已關閉就不做）"""
        def run():
            if not self.alive:
                return
            try:
                fn()
            except tk.TclError:
                pass
        self.root.after(0, run)

    def _new_token(self):
        self.token += 1
        self._busy = False
        return self.token

    def _auto_retry(self, label, fn, prefix=""):
        """倒數 AUTO_RETRY_SEC 秒後自動執行 fn；期間換了階段（token 改變）就取消"""
        self.auto_fails += 1
        if self.auto_fails > AUTO_RETRY_MAX:
            label.config(text=(prefix + "　" if prefix else "") +
                         "已自動重試多次，請檢查後按「重試」", fg=YELLOW)
            return
        tok = self.token

        def tick(n):
            if not self.alive or tok != self.token:
                return
            if n <= 0:
                fn()
                return
            label.config(text=(prefix + "　" if prefix else "") + f"{n} 秒後自動重新開始…",
                         fg=YELLOW if not prefix else label.cget("fg"))
            self.root.after(1000, lambda: tick(n - 1))
        tick(AUTO_RETRY_SEC)

    def _countdown(self, label, sec, fn, fmt, color=YELLOW):
        """倒數 sec 秒後自動執行 fn（不算失敗次數）；期間換了階段（token 改變）就取消。
        fmt 例如 "{n} 秒後自動進入人臉…"。"""
        tok = self.token

        def tick(n):
            if not self.alive or tok != self.token:
                return
            if n <= 0:
                fn()
                return
            try:
                label.config(text=fmt.format(n=n), fg=color)
            except tk.TclError:
                return
            self.root.after(1000, lambda: tick(n - 1))
        tick(sec)

    @staticmethod
    def _clear(frame):
        for w in frame.winfo_children():
            w.destroy()

    def _btn(self, parent, text, cmd, color=ACCENT, fg=WHITE, big=False):
        b = style_button(tk.Button(parent, text=text, command=cmd, bg=color, fg=fg,
                                   font=self.f_big if big else self.f_normal))
        b.pack(side="left", padx=6, ipadx=16 if big else 12, ipady=6 if big else 5)
        return b

    # ---------- 版面 ----------
    def cfg_cam(self):
        """系統設定裡指定的攝影機（沒指定回傳 None＝自動偵測）"""
        return self.app.cfg.get("camera_index")

    def start(self):
        if self.mode == "new":
            enroll_module.preload()        # 開機時通常已經做好；還沒的話在背景補做（不會卡畫面）
        self.app.stage = "enroll"
        self.app._clear_content()
        c = self.app.content

        adding = self.mode != "new"
        title = (f"🎙 {'重錄' if self.voice_replace else '補錄'}聲音：{self.name}"
                 if self.mode == "voice" else
                 f"👆 補登指紋：{self.name}" if adding else "👤 註冊新使用者")
        tk.Label(c, text=title, font=self.f_big, bg=BG, fg=WHITE).pack()
        row = tk.Frame(c, bg=BG)
        row.pack(pady=(4, 8))
        self.step_lbls = []
        for i, s in enumerate([] if adding else self.STEPS):
            if i:
                tk.Label(row, text="───", bg=BG, fg=BORDER, font=self.f_small).pack(side="left")
            lbl = tk.Label(row, text=f"{i + 1} {s}", bg=BG, fg=GRAY, font=self.f_normal, padx=4)
            lbl.pack(side="left")
            self.step_lbls.append(lbl)

        self.footer = tk.Frame(c, bg=BG)
        self.footer.pack(side="bottom", fill="x", pady=(4, 0))
        self.cancel_btn = tk.Button(self.footer,
                                    text="✖ 取消" if adding else "✖ 取消註冊",
                                    font=self.f_small,
                                    bg=BG, fg=GRAY, activebackground=CARD, relief="flat",
                                    cursor="hand2", command=self.cancel)
        style_button(self.cancel_btn)
        self.cancel_btn.pack(side="left", ipadx=8, ipady=3)
        self.footer_right = tk.Frame(self.footer, bg=BG)
        self.footer_right.pack(side="right")

        self.body = tk.Frame(c, bg=BG)
        self.body.pack(fill="both", expand=True)
        if self.mode == "voice":
            enroll_module.clear_temp_clips(self.pid)
            self.app._set_status(f"補錄聲音：{self.name}（{self.pid}）")
            self._start_voice()
        elif adding:
            self.app._set_status(f"補登指紋：{self.name}（{self.pid}）")
            self._start_finger()
        else:
            self._show_info()

    def _set_step(self, idx, skipped=()):
        for i, lbl in enumerate(self.step_lbls):
            name = self.STEPS[i]
            if i in skipped:
                lbl.config(text=f"⊘ {name}", fg=GRAY)
            elif i < idx:
                lbl.config(text=f"✓ {name}", fg=GREEN)
            elif i == idx:
                lbl.config(text=f"{i + 1} {name}", fg=YELLOW)
            else:
                lbl.config(text=f"{i + 1} {name}", fg=GRAY)

    def _skipped_steps(self):
        return (1,) if self.finger_skipped else ()

    # ================= ① 基本資料 =================
    def _show_info(self):
        self.phase = "info"
        self._new_token()
        self._set_step(0)
        self._clear(self.body)
        b = self.body

        tk.Label(b, text="姓名（可用中文）", font=self.f_normal, bg=BG, fg=YELLOW).pack(
            anchor="w", padx=80, pady=(10, 4))
        self.name_var = tk.StringVar()
        entry = tk.Entry(b, textvariable=self.name_var, font=self.f_big, bg=CARD, fg=WHITE,
                         insertbackground=WHITE, relief="flat", justify="center")
        entry.pack(fill="x", padx=80, ipady=8)
        entry.focus_set()
        entry.bind("<Return>", lambda e: self._begin())

        tk.Label(b, text="約需 3 分鐘：指紋（3 個部位）→ 人臉（5 個角度）→ 聲紋（朗讀 8 句話）",
                 font=self.f_normal, bg=BG, fg=GRAY).pack(pady=(14, 8))

        dev = tk.Frame(b, bg=CARD)
        dev.pack(fill="x", padx=80, pady=4)
        tk.Label(dev, text="裝置檢查", font=self.f_normal, bg=CARD, fg=YELLOW).pack(
            anchor="w", padx=14, pady=(8, 2))
        self.dev_lbls = {}
        for key, title in [("finger", "指紋裝置"), ("cam", "攝影機"), ("mic", "麥克風")]:
            lbl = tk.Label(dev, text=f"⏳ {title}：檢查中…", font=self.f_normal,
                           bg=CARD, fg=GRAY, anchor="w")
            lbl.pack(fill="x", padx=14)
            self.dev_lbls[key] = (lbl, title)
        tk.Frame(dev, bg=CARD, height=8).pack()

        btns = tk.Frame(b, bg=BG)
        btns.pack(pady=18)
        self._btn(btns, "開始註冊 ➜", self._begin, GREEN, "#000000", big=True)
        threading.Thread(target=self._check_devices, daemon=True).start()

    def _dev_set(self, key, ok, text):
        self.device[key] = ok
        lbl, title = self.dev_lbls[key]
        lbl.config(text=f"{'✅' if ok else '❌'} {title}：{text}", fg=GREEN if ok else RED)

    def _check_devices(self):
        try:
            f_ok, f_info = finger_module.info()
            f_text = (f"已存 {f_info.get('count')} 枚 / 容量 {f_info.get('capacity')}"
                      if f_ok else f"{f_info}（可略過）")
            self._ui(lambda: self._dev_set("finger", f_ok, f_text))

            if self.mode == "new" and self.alive:
                # 找攝影機的同時直接把它開著熱機（輸入姓名的時候就準備好，進人臉步驟不用再開）
                t = time.time()
                face_module.open_camera(self.cfg_cam())
                for _ in range(5):
                    face_module.read_frame()       # 丟掉剛開機的暗畫面，讓自動曝光先調好
                print(f"[註冊] 攝影機熱機完成 {time.time() - t:.1f} 秒")
                if not self.alive:                  # 熱機途中按了取消
                    face_module.close_camera()
            cam = face_module.get_camera()
            cams = face_module.list_cameras()
            self.cam_index = cam
            c_ok = cam is not None
            c_text = cams.get(cam, f"編號 {cam}") if c_ok else "找不到可用的攝影機"
            self._ui(lambda: self._dev_set("cam", c_ok, c_text))

            mic = voice_module.get_microphone()
            m_ok = mic is not None
            m_text = dict(voice_module.list_microphones()).get(mic, f"編號 {mic}") if m_ok \
                else "找不到麥克風"
            self._ui(lambda: self._dev_set("mic", m_ok, m_text))
        except Exception:
            traceback.print_exc()

    def _begin(self):
        if self.phase != "info":
            return
        name = self.name_var.get().strip()
        if not name:
            messagebox.showwarning("請輸入姓名", "請先輸入要註冊的姓名", parent=self.root)
            return
        if self.device["cam"] is False:
            messagebox.showerror("攝影機無法使用", "找不到可用的攝影機，請到系統設定確認",
                                 parent=self.root)
            return
        if self.device["mic"] is False:
            messagebox.showerror("麥克風無法使用", "找不到麥克風，請到系統設定確認",
                                 parent=self.root)
            return
        existing = [n for _, n in user_module.list_users()]
        if name in existing and not messagebox.askyesno(
                "姓名重複", f"已經有使用者叫「{name}」，仍要繼續註冊嗎？", parent=self.root):
            return

        self.name = name
        self.pid = user_module.next_person_id()
        self.app._set_status(f"註冊 {name}（編號 {self.pid}）")

        if self.device["finger"] is False:
            if messagebox.askyesno(
                    "指紋裝置未連線",
                    "目前連不到指紋裝置（ESP32）。\n\n要略過指紋，只註冊人臉與聲紋嗎？\n"
                    "（注意：沒有指紋的使用者，開鎖時第一關無法通過）",
                    parent=self.root):
                self._finger_skip()
            else:
                self.pid = None
            return
        enroll_module.prewarm_camera(self.cam_index)    # 按指紋的同時先把攝影機熱機
        self._start_finger()

    # ================= ② 指紋 =================
    def _start_finger(self):
        self.phase = "finger_wait"
        self._set_step(1)
        self._clear(self.body)
        b = self.body

        wrap = tk.Frame(b, bg=BG)
        wrap.pack(pady=4)
        self.art = FingerArt(wrap)
        self.art.canvas.pack(side="left", padx=(0, 30))

        right = tk.Frame(wrap, bg=BG)
        right.pack(side="left")
        self.f_head = tk.Label(right, text="", font=self.f_normal, bg=BG, fg=GRAY)
        self.f_head.pack(anchor="w")
        self.f_main = tk.Label(right, text="", font=self.f_big, bg=BG, fg=YELLOW,
                               wraplength=420, justify="left")
        self.f_main.pack(anchor="w", pady=(10, 4))
        self.f_sub = tk.Label(right, text="", font=self.f_normal, bg=BG, fg=GRAY,
                              wraplength=420, justify="left")
        self.f_sub.pack(anchor="w")
        self.f_dots = tk.Label(right, text="", font=("Segoe UI Symbol", 18), bg=BG, fg=GREEN)
        self.f_dots.pack(anchor="w", pady=(14, 4))
        self.f_msg = tk.Label(right, text="", font=self.f_normal, bg=BG, fg=RED,
                              wraplength=420, justify="left")
        self.f_msg.pack(anchor="w")

        self.f_btns = tk.Frame(b, bg=BG)
        self.f_btns.pack(pady=10)
        self._finger_new()

    def _dots(self, done):
        self.f_dots.config(text=" ".join("●" if i < done else "○" for i in range(PRESSES)))

    def _finger_new(self):
        """開始登錄一隻新手指"""
        self.round = 0
        self.cur_fids = []
        self.art.reset()
        self._finger_round()

    def _finger_round(self):
        r = self.round
        part, main, sub = FINGER_ROUNDS[r]
        tok = self._new_token()
        self.phase = "finger"
        self.fid = finger_module.next_free_id(exclude=self.session_fids)
        prefix = "新增" if self.mode == "add_finger" else ""
        self.f_head.config(text=f"{prefix}第 {self.finger_count + 1} 隻手指　·　部位 {r + 1}/3：{part}")
        self.f_main.config(text="連線指紋裝置中…", fg=YELLOW)
        self.f_sub.config(text="")
        self.f_msg.config(text="")
        self._dots(r * 2)
        self.art.set_progress(r * 2, target=r)
        self._clear(self.f_btns)
        if self.finger_count == 0 and self.mode == "new":
            self._btn(self.f_btns, "⏭ 略過指紋", self._finger_skip_confirm, BG, GRAY)

        fid, check_dup = self.fid, (r == 0)

        def work():
            ok, msg = finger_module.enroll_start(fid, dup=check_dup)
            self._ui(lambda: self._finger_started(ok, msg, tok))
        threading.Thread(target=work, daemon=True).start()

    def _finger_started(self, ok, msg, tok):
        if tok != self.token or self.phase != "finger":
            return
        if not ok:
            self._finger_problem(msg, self._finger_round)
            return
        self._finger_poll(tok)

    def _finger_poll(self, tok):
        if tok != self.token or self.phase != "finger":
            return
        if not self._busy:
            self._busy = True

            def work():
                st = finger_module.enroll_status()
                self._ui(lambda: self._finger_status(st, tok))
            threading.Thread(target=work, daemon=True).start()
        self.root.after(POLL_MS, lambda: self._finger_poll(tok))

    def _finger_status(self, st, tok):
        if tok != self.token or self.phase != "finger":
            return
        self._busy = False
        state = st.get("state")
        msg = st.get("msg", "")
        hint = st.get("hint", "")

        if state == "retry":
            return                        # WiFi 卡一下，下一輪再問
        if state == "offline":
            self._finger_problem("連不到指紋裝置，請確認門鎖電源，電腦有連到門鎖 WiFi", self._finger_round)
            return
        if state == "idle":
            self._finger_problem("指紋裝置中斷了（可能重新開機），請重試", self._finger_round)
            return
        if st.get("id") != self.fid:
            return   # 還是上一輪的回應

        r = self.round
        part, main, sub = FINGER_ROUNDS[r]

        # 第一次按壓時檢查這隻手指是否已被註冊
        dup = st.get("dup", -1)
        if r == 0 and isinstance(dup, int) and dup >= 0 and state in ("remove", "place2", "done"):
            owner = finger_module.person_of(dup)
            if dup in self.session_fids or owner == self.pid:
                self._finger_dup("這隻手指已經登錄過了，請換另一隻手指")
                return
            if owner:
                who = user_module.get_display_name(owner)
                self._finger_dup(f"這隻手指已經註冊給「{who}」，請換另一隻手指")
                return

        if state == "lift":
            self.f_main.config(text="請先把手指移開感測器", fg=YELLOW)
            self.f_sub.config(text="")
        elif state == "place1":
            self.f_main.config(text=main, fg=YELLOW)
            self.f_sub.config(text=WEAK_TIP if hint == "weak" else sub)
            self._dots(r * 2)
        elif state == "remove" and hint == "mismatch":
            # 第二次按的位置和第一次差太多：第一次的結果還留著，只要重按第二次
            self.f_main.config(text="位置跟剛才差太多，請先移開手指", fg=YELLOW)
            self.f_sub.config(text="不用從頭來，等一下再按一次就好")
        elif state == "remove":
            self.f_main.config(text="很好！請把手指移開", fg=GREEN)
            self.f_sub.config(text="")
            self._dots(r * 2 + 1)
            self.art.set_progress(r * 2 + 1, target=r)
        elif state == "place2":
            self.f_main.config(text="再按一次，同一個位置", fg=YELLOW)
            self.f_sub.config(text=WEAK_TIP if hint == "weak" else
                              "放回跟第一次一樣的位置" if hint == "mismatch" else sub)
        elif state == "done":
            self.auto_fails = 0
            finger_module.bind(self.fid, self.pid)
            self.session_fids.append(self.fid)
            self.cur_fids.append(self.fid)
            self._dots(r * 2 + 2)
            self.phase = "finger_wait"
            self._new_token()
            if r < len(FINGER_ROUNDS) - 1:
                self.art.set_progress(r * 2 + 2, target=r + 1)
                self.f_main.config(text=f"✓ {part}完成", fg=GREEN)
                self.f_sub.config(text="準備下一個部位…")
                self.round += 1
                self.root.after(900, self._finger_round)
            else:
                self.art.set_progress(PRESSES, target=None)
                self.f_main.config(text="✓ 三個部位都完成了", fg=GREEN)
                self.f_sub.config(text="")
                self.root.after(900, self._finger_verify)
            return
        elif state == "error":
            self._finger_problem(msg or "指紋登錄失敗", self._finger_round)
            return

        self.f_msg.config(text=msg if "清楚" in msg else "", fg=YELLOW)

    def _finger_dup(self, text):
        threading.Thread(target=finger_module.enroll_cancel, daemon=True).start()
        self._finger_problem(text, self._finger_round, title="請換一隻手指")

    def _finger_problem(self, msg, retry, title="這一步沒有完成", auto=True):
        self.phase = "finger_wait"
        self._new_token()
        self.f_main.config(text=title, fg=RED)
        self.f_sub.config(text="")
        if auto:
            self._auto_retry(self.f_sub, retry)
        self.f_msg.config(text=msg, fg=RED)
        self._clear(self.f_btns)
        self._btn(self.f_btns, "🔁 重試", retry)
        if self.mode == "add_finger":
            if self.finger_count > 0:
                self._btn(self.f_btns, "完成 ✓", self._finish_add, GREEN, "#000000")
        elif self.finger_count == 0:
            self._btn(self.f_btns, "⏭ 略過指紋", self._finger_skip_confirm, BG, GRAY)
        else:
            self._btn(self.f_btns, "下一步：人臉 ➜", self._start_face, GREEN, "#000000")

    # --- 最後確認：再按一次，確定認得出來 ---
    def _finger_verify(self):
        tok = self._new_token()
        self.phase = "finger_verify"
        self.vfails = 0
        self.v_lifted = False
        self.f_head.config(text=f"第 {self.finger_count + 1} 隻手指　·　最後確認")
        self.f_main.config(text="最後確認：請再按一次", fg=YELLOW)
        self.f_sub.config(text="隨意按壓剛剛登錄的手指，確認可以被辨識")
        self.f_msg.config(text="")
        self._clear(self.f_btns)
        self._verify_poll(tok)

    def _verify_poll(self, tok):
        if tok != self.token or self.phase != "finger_verify":
            return
        if not self._busy:
            self._busy = True

            def work():
                r = finger_module.scan()
                self._ui(lambda: self._verify_result(r, tok))
            threading.Thread(target=work, daemon=True).start()
        self.root.after(300, lambda: self._verify_poll(tok))

    def _verify_result(self, r, tok):
        if tok != self.token or self.phase != "finger_verify":
            return
        self._busy = False
        res = r.get("result")

        if res == "retry":
            return                        # WiFi 卡一下，下一輪再問
        if res in ("no_finger", "busy"):
            self.v_lifted = True
            return
        if res in ("offline", "no_sensor"):
            self._finger_problem("連不到指紋裝置", self._finger_verify)
            return
        if not self.v_lifted:
            self.f_msg.config(text="請先把手指移開，再重新按一次", fg=YELLOW)
            return
        if res in ("bad_image", "read_error", "search_error"):
            self.f_msg.config(text="讀取不清楚，請重新按壓", fg=YELLOW)
            self.v_lifted = False
            return

        if res == "match" and finger_module.person_of(r.get("id")) == self.pid:
            self._finger_success(r.get("confidence"))
            return

        self.vfails += 1
        self.v_lifted = False
        if self.vfails < VERIFY_MAX_FAILS:
            self.f_msg.config(text=f"沒有比對成功（{self.vfails}/{VERIFY_MAX_FAILS}），"
                                   f"請移開後再按一次", fg=RED)
            return
        self.phase = "finger_wait"
        self._new_token()
        self.f_main.config(text="確認沒有通過，重新登錄這隻手指", fg=RED)
        self.f_msg.config(text="按壓時手指放平、稍微用力", fg=RED)
        self._clear(self.f_btns)
        self._btn(self.f_btns, "🔁 立即重新登錄", self._finger_redo)
        self._btn(self.f_btns, "略過確認，繼續 ➜", lambda: self._finger_success(None), BG, GRAY)
        self._auto_retry(self.f_sub, self._finger_redo)

    def _finger_redo(self):
        fids = list(self.cur_fids)
        for fid in fids:
            if fid in self.session_fids:
                self.session_fids.remove(fid)
        threading.Thread(target=lambda: [finger_module.delete(f) for f in fids],
                         daemon=True).start()
        self._finger_new()

    def _finger_success(self, confidence):
        self.phase = "finger_wait"
        self._new_token()
        self.auto_fails = 0
        self.finger_count += 1
        self.finger_conf = confidence
        self.art.set_progress(PRESSES, target=None)
        self._dots(PRESSES)
        self.f_head.config(text=f"已登錄 {self.finger_count} 隻手指")
        self.f_main.config(text="✓ 指紋登錄完成", fg=GREEN)
        conf_txt = f"信心值 {confidence}　·　" if confidence is not None else ""
        self.f_sub.config(text=f"{conf_txt}共 {len(self.session_fids)} 個樣本")
        self._clear(self.f_btns)
        self._btn(self.f_btns, "＋ 再登錄一隻手指", self._finger_new)
        if self.mode == "add_finger":
            self._btn(self.f_btns, "完成 ✓", self._finish_add, GREEN, "#000000", big=True)
            nxt, fmt = self._finish_add, "{n} 秒後自動完成（要再登錄一隻手指請按左邊按鈕）"
        else:
            self._btn(self.f_btns, "下一步：人臉 ➜", self._start_face, GREEN, "#000000", big=True)
            nxt, fmt = self._start_face, "{n} 秒後自動進入人臉（要再登錄一隻手指請按左邊按鈕）"
        # 自動進下一步；按「再登錄一隻手指」會換 token，倒數自動取消
        self._countdown(self.f_msg, FINGER_NEXT_SEC, nxt, fmt)

    def _finger_skip_confirm(self):
        if messagebox.askyesno("略過指紋",
                               "確定要略過指紋嗎？\n沒有指紋的使用者，開鎖時第一關無法通過。",
                               parent=self.root):
            threading.Thread(target=finger_module.enroll_cancel, daemon=True).start()
            fids = list(self.session_fids)
            self.session_fids.clear()
            threading.Thread(target=lambda: [finger_module.delete(f) for f in fids],
                             daemon=True).start()
            self._finger_skip()

    def _finger_skip(self):
        self.finger_skipped = True
        self.finger_count = 0
        self._start_face()

    # ================= ③ 人臉 =================
    def _start_face(self):
        self._new_token()
        self.phase = "face"
        self._set_step(2, self._skipped_steps())
        self._clear(self.body)
        b = self.body

        self.fc_main = tk.Label(b, text="正在開啟攝影機…", font=self.f_big, bg=BG, fg=YELLOW)
        self.fc_main.pack()
        self.fc_sub = tk.Label(b, text="", font=self.f_normal, bg=BG, fg=GRAY)
        self.fc_sub.pack()
        self.fc_video = tk.Label(b, bg=CARD)
        self.fc_video.pack(pady=6)

        chips = tk.Frame(b, bg=BG)
        chips.pack()
        self.fc_chips = []
        for p in enroll_module.FACE_POSES:
            lbl = tk.Label(chips, text=f"○ {p['name']}", font=self.f_normal, bg=BG, fg=GRAY,
                           padx=10)
            lbl.pack(side="left")
            self.fc_chips.append(lbl)

        self.fc_btns = tk.Frame(b, bg=BG)
        self.fc_btns.pack(pady=4)
        self.root.after(50, self._face_open)

    def _face_open(self):
        if self.phase != "face":
            return
        cam = self.cam_index if self.cam_index is not None else face_module.get_camera()
        if cam is None:
            self._face_problem("找不到可用的攝影機，請到系統設定選擇")
            return
        self.face = enroll_module.FaceEnroller(self.pid)
        ok, msg = self.face.open(cam)
        if not ok:
            self.face = None
            self._face_problem(msg)
            return
        self._clear(self.fc_btns)
        self._clear(self.footer_right)
        self._btn(self.footer_right, "↺ 重新拍攝", self._face_restart, BG, GRAY)
        self._face_loop()

    def _face_problem(self, msg):
        self.fc_main.config(text="攝影機無法使用", fg=RED)
        self.fc_sub.config(text=msg, fg=RED)
        self._clear(self.fc_btns)
        self._btn(self.fc_btns, "🔁 重試", self._face_open)
        self._new_token()
        self._auto_retry(self.fc_main, self._face_open, "攝影機無法使用")

    def _face_restart(self):
        if self.face:
            self.face.reset()

    def _face_loop(self):
        if self.phase != "face" or self.face is None:
            return
        try:
            frame, st = self.face.step()
        except Exception:
            traceback.print_exc()
            frame, st = None, None

        if frame is not None:
            frame = cv2.resize(frame, (448, 336))
            img = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
            self.fc_video.config(image=img)
            self.fc_video.image = img

        if st:
            for i, lbl in enumerate(self.fc_chips):
                name = enroll_module.FACE_POSES[i]["name"]
                if i < st["pose_index"]:
                    lbl.config(text=f"✓ {name}", fg=GREEN)
                elif i == st["pose_index"]:
                    lbl.config(text=f"▶ {name}", fg=YELLOW)
                else:
                    lbl.config(text=f"○ {name}", fg=GRAY)
            self.fc_main.config(text=st["guide"], fg=GREEN if st["matched"] else YELLOW)
            self.fc_sub.config(text=st["msg"] or f"已拍 {st['saved']} / {st['total']} 張",
                               fg=YELLOW if st["msg"] else GRAY)
            if st["done"]:
                self._face_done(st)
                return
        self.root.after(15, self._face_loop)

    def _face_done(self, st):
        self.phase = "face_wait"
        self.face_saved = st["saved"]
        self.face.close()
        self.face = None
        self._clear(self.footer_right)
        self.fc_main.config(text="✓ 人臉採集完成", fg=GREEN)
        self.fc_sub.config(text=f"共 {self.face_saved} 張（5 個角度）", fg=GRAY)
        self._clear(self.fc_btns)
        self.root.after(1000, self._start_voice)

    # ================= ④ 聲紋 =================
    def _start_voice(self):
        self._new_token()
        self.phase = "voice"
        self._set_step(3, self._skipped_steps())
        self._clear(self.body)
        b = self.body
        self.v_idx = 0

        tk.Label(b, text="請用平常的音量和速度，唸出下面這句話", font=self.f_normal,
                 bg=BG, fg=GRAY).pack(pady=(14, 6))
        card = tk.Frame(b, bg=CARD)
        card.pack(fill="x", padx=80, pady=6)
        self.v_sentence = tk.Label(card, text="", font=self.f_title, bg=CARD, fg=WHITE,
                                   wraplength=620)
        self.v_sentence.pack(pady=30)
        self.v_count = tk.Label(b, text="", font=self.f_normal, bg=BG, fg=GRAY)
        self.v_count.pack(pady=(6, 2))
        self.v_bar = Bar(b, width=520)
        self.v_bar.canvas.pack(pady=4)
        self.v_dots = tk.Label(b, text="", font=("Segoe UI Symbol", 16), bg=BG, fg=GREEN)
        self.v_dots.pack()
        self.v_msg = tk.Label(b, text="", font=self.f_normal, bg=BG, fg=GRAY, wraplength=640)
        self.v_msg.pack(pady=6)
        self.v_btns = tk.Frame(b, bg=BG)
        self.v_btns.pack(pady=6)
        self.voice_paused = False
        self._voice_show()

    def _voice_pause(self):
        """暫停自動錄音（想休息或環境突然變吵時）"""
        if self.phase != "voice":
            return
        self.voice_paused = True
        self._new_token()                 # 取消倒數
        self.v_msg.config(text="已暫停，準備好再按「開始錄音」", fg=GRAY)
        self._voice_show(auto=False)

    def _voice_start_now(self):
        self.voice_paused = False
        self._voice_record()

    def _voice_show(self, auto=True):
        n = len(enroll_module.VOICE_SENTENCES)
        if self.v_idx >= n:
            self._voice_build()
            return
        self.phase = "voice"
        self.v_sentence.config(text=f"「{enroll_module.VOICE_SENTENCES[self.v_idx]}」", fg=WHITE)
        self.v_count.config(text=f"第 {self.v_idx + 1} / {n} 句")
        self.v_dots.config(text=" ".join("●" if i < self.v_idx else "○" for i in range(n)))
        self.v_bar.set(0)
        self._clear(self.v_btns)
        self._btn(self.v_btns, "🎤 開始錄音", self._voice_start_now, GREEN, "#000000", big=True)
        if not self.voice_paused:
            self._btn(self.v_btns, "⏸ 暫停", self._voice_pause, BG, GRAY)
        if self.v_idx > 0:
            self._btn(self.v_btns, "↺ 重錄上一句", self._voice_redo_last, BG, GRAY)
        if auto and not self.voice_paused:
            self._new_token()             # 舊的倒數作廢
            done = self.v_msg.cget("text") if self.v_msg.cget("text").startswith("✓") else ""
            prefix = (done + "　") if done else ""
            self._countdown(self.v_msg, VOICE_AUTO_SEC, self._voice_record,
                            prefix + "{n} 秒後開始錄音，聽到「嗶」就唸", GREEN if done else YELLOW)

    def _voice_record(self):
        if self.phase != "voice":
            return
        tok = self._new_token()
        self.phase = "voice_rec"
        self._clear(self.v_btns)
        self.v_msg.config(text="● 錄音中…請唸出上面的句子" +
                          ("（數字一個一個唸，1 唸「一」）" if enroll_module._is_code_sentence(self.v_idx)
                           else ""), fg=RED)
        _beep()
        idx, pid = self.v_idx, self.pid
        seconds = (voice_module.CODE_RECORD_SECONDS if enroll_module._is_code_sentence(idx)
                   else voice_module.RECORD_SECONDS)
        start = [None]

        def tick():
            if tok != self.token or self.phase != "voice_rec":
                return
            if start[0] is None:
                start[0] = time.time()
            self.v_bar.set((time.time() - start[0]) / seconds)
            self.root.after(50, tick)
        tick()

        def work():
            try:
                time.sleep(0.2)               # 等提示音結束，避免錄進去
                ok, msg, rms = enroll_module.record_clip(pid, idx, self.v_prefix)
            except Exception as e:
                traceback.print_exc()
                ok, msg, rms = False, f"錄音錯誤：{e}", 0.0
            self._ui(lambda: self._voice_recorded(ok, msg, rms, tok))
        threading.Thread(target=work, daemon=True).start()

    def _voice_recorded(self, ok, msg, rms, tok):
        if tok != self.token or self.phase != "voice_rec":
            return
        self.phase = "voice"
        if ok:
            self.auto_fails = 0
            level = "▮" * min(5, int(rms / 0.02) + 1) + "▯" * (5 - min(5, int(rms / 0.02) + 1))
            self.v_msg.config(text=f"✓ 錄好了　音量 {level}", fg=GREEN)
            self.v_idx += 1
            self._voice_show()
        else:
            self.v_msg.config(text=msg, fg=RED)
            self._voice_show(auto=False)
            if not self.voice_paused:
                self._auto_retry(self.v_msg, self._voice_record, msg)

    def _voice_redo_last(self):
        if self.phase != "voice" or self.v_idx == 0:
            return
        self._new_token()                 # 取消自動重錄倒數
        self.v_idx -= 1
        enroll_module.delete_clip(self.pid, self.v_idx, self.v_prefix)
        self.v_msg.config(text="已刪除上一句，請重新錄製", fg=GRAY)
        self._voice_show()

    def _voice_redo_all(self):
        if self.mode == "voice":
            enroll_module.clear_temp_clips(self.pid)
        else:
            enroll_module.delete_all_clips(self.pid)
        self.v_idx = 0
        self.v_msg.config(text="已清除，請重新錄製", fg=GRAY)
        self._voice_show()

    def _voice_build(self):
        tok = self._new_token()
        self.phase = "voice_build"
        self._clear(self.v_btns)
        self.v_count.config(text="")
        self.v_dots.config(text=" ".join("●" for _ in enroll_module.VOICE_SENTENCES))
        self.v_sentence.config(text="建立聲紋中…", fg=YELLOW)
        self.v_bar.set(1, GREEN)
        pid = self.pid

        def work():
            try:
                if self.mode == "voice":
                    enroll_module.commit_voice(pid, self.voice_replace)
                res = enroll_module.build_voiceprint(pid)
            except Exception as e:
                traceback.print_exc()
                res = (False, f"建立聲紋失敗：{e}", 0.0, 0.0)
            self._ui(lambda: self._voice_built(*res, tok))
        threading.Thread(target=work, daemon=True).start()

    def _voice_built(self, ok, msg, avg, low, tok):
        if tok != self.token or self.phase != "voice_build":
            return
        self.phase = "voice_wait"
        self._clear(self.v_btns)
        if not ok:
            self.v_sentence.config(text="聲紋建立失敗", fg=RED)
            self.v_msg.config(text=msg, fg=RED)
            self._btn(self.v_btns, "🔁 重錄全部", self._voice_redo_all)
            return
        self.voice_score = avg
        if self.mode == "voice":
            # 補錄的聲音（例如感冒）本來就和原本的不太一樣，不用一致性來擋
            self.v_sentence.config(text="✓ 聲音已更新", fg=GREEN)
            self.v_msg.config(text="", fg=GREEN)
            self.root.after(800, self._finish_voice)
            return
        if avg < 0.78:
            self.v_sentence.config(text="聲紋一致性偏低", fg=YELLOW)
            self.v_msg.config(text=f"一致性 {avg:.2f}（最低一句 {low:.2f}）。可能環境太吵，"
                                   f"或有句子沒唸完整，建議重錄。", fg=YELLOW)
            self._btn(self.v_btns, "🔁 重錄全部", self._voice_redo_all)
            self._btn(self.v_btns, "仍然完成 ➜", self._finish, BG, GRAY)
            return
        self.v_sentence.config(text="✓ 聲紋建立完成", fg=GREEN)
        self.v_msg.config(text=f"一致性 {avg:.2f}", fg=GREEN)
        self.root.after(1000, self._finish)

    # ================= ⑤ 完成 =================
    def _finish(self):
        self._new_token()
        self.phase = "done"
        user_module.set_display_name(self.pid, self.name)
        self._set_step(4, self._skipped_steps())
        self.cancel_btn.pack_forget()
        self._clear(self.body)
        b = self.body

        tk.Label(b, text="✅", font=("Arial", 54), bg=BG, fg=GREEN).pack(pady=(6, 0))
        tk.Label(b, text=f"{self.name} 註冊完成", font=self.f_title, bg=BG, fg=GREEN).pack()

        card = tk.Frame(b, bg=CARD)
        card.pack(padx=120, pady=12, fill="x")
        if self.finger_skipped:
            finger_txt = "未登錄（已略過）"
        else:
            finger_txt = f"{self.finger_count} 隻手指，{len(self.session_fids)} 個樣本"
        voice_txt = f"{len(enroll_module.VOICE_SENTENCES)} 句"
        if self.voice_score is not None:
            voice_txt += f"（一致性 {self.voice_score:.2f}）"
        rows = [("系統編號", self.pid), ("指紋", finger_txt),
                ("人臉", f"{self.face_saved} 張（5 個角度）"), ("聲紋", voice_txt)]
        for k, v in rows:
            r = tk.Frame(card, bg=CARD)
            r.pack(fill="x", padx=20, pady=3)
            tk.Label(r, text=k, font=self.f_normal, bg=CARD, fg=GRAY, width=8,
                     anchor="w").pack(side="left")
            tk.Label(r, text=v, font=self.f_normal, bg=CARD, fg=WHITE, anchor="w").pack(side="left")
        if self.finger_skipped:
            tk.Label(card, text="⚠ 沒有指紋：開鎖時第一關無法通過", font=self.f_normal,
                     bg=CARD, fg=YELLOW).pack(pady=(4, 8))

        self.done_msg = tk.Label(b, text="⏳ 更新人臉資料庫中（約 5 秒）…", font=self.f_normal,
                                 bg=BG, fg=YELLOW)
        self.done_msg.pack(pady=4)
        self.done_btns = tk.Frame(b, bg=BG)
        self.done_btns.pack(pady=8)
        self.app._set_status(f"{self.name} 註冊完成，更新人臉資料庫中…")

        pid, known = self.pid, dict(self.app.known)

        def work():
            try:
                new_known, n = enroll_module.update_face_cache(pid, known)
            except Exception:
                traceback.print_exc()
                new_known, n = known, 0
            self._ui(lambda: self._finish_ready(new_known, n))
        threading.Thread(target=work, daemon=True).start()

    def _finish_ready(self, known, n_valid):
        self.app.known = known
        if n_valid == 0:
            self.done_msg.config(text="⚠ 人臉照片沒有偵測到有效的臉，建議刪除後重新註冊",
                                 fg=RED)
        else:
            self.done_msg.config(text=f"✓ 人臉資料庫已更新（有效照片 {n_valid} 張）", fg=GREEN)
        names = [user_module.get_display_name(p) for p in sorted(known.keys())]
        self.app._set_status(f"就緒　已註冊：{', '.join(names)}")
        self._btn(self.done_btns, "🔓 立即測試開鎖", self._go_verify, GREEN, "#000000", big=True)
        self._btn(self.done_btns, "返回主選單", self._go_menu)

    def _finish_add(self):
        """補登指紋模式結束"""
        self.phase = "done"
        n, k = self.finger_count, len(self.session_fids)
        self._close()
        self.app._set_status(f"已為 {self.name} 補登 {n} 隻手指（{k} 個樣本）")
        self.on_exit()

    def _finish_voice(self):
        """補錄聲音模式結束"""
        if not self.alive:
            return
        self.phase = "done"
        self._close()
        what = "重錄" if self.voice_replace else "補錄"
        self.app._set_status(f"已為 {self.name} {what}聲音")
        self.on_exit()

    def _go_verify(self):
        self._close()
        self.app._start_verify()

    def _go_menu(self):
        self._close()
        self.app._show_menu()

    # ================= 取消 / 關閉 =================
    def _close(self):
        self.alive = False
        self.phase = "closed"
        self._new_token()
        if self.face is not None:
            self.face.close()
            self.face = None
        face_module.close_camera()         # 熱機中、還沒用到的攝影機也要關掉
        if self.app.enroll_page is self:
            self.app.enroll_page = None

    def _discard_data(self, sync=False):
        """刪除這次註冊產生的所有資料（指紋樣本、照片、錄音）"""
        pid, fids = self.pid, list(self.session_fids)
        self.session_fids.clear()

        remove_folder = self.mode == "new"     # 補登模式：只刪這次的指紋，不動原本資料

        if self.mode == "voice":               # 補錄模式：只刪暫存錄音，沒有動到指紋
            enroll_module.clear_temp_clips(pid)
            return

        def work():
            finger_module.enroll_cancel()
            for fid in fids:
                finger_module.delete(fid)
            if remove_folder:
                enroll_module.rollback(pid)
        if sync:
            for fid in fids:
                finger_module.unbind(fid)      # 先解除對照（本機、很快）
            if remove_folder:
                enroll_module.rollback(pid)
            threading.Thread(target=work, daemon=True).start()
        else:
            threading.Thread(target=work, daemon=True).start()

    def cancel(self):
        if self.mode == "voice":
            if self.phase in ("voice_build", "voice_wait", "done"):
                return                         # 已經在套用了，等它完成
            if self.v_idx and not messagebox.askyesno(
                    "取消", "確定要取消嗎？\n這次錄的聲音會刪除，原本的聲紋不受影響。",
                    parent=self.root):
                return
            self._close()
            self._discard_data()
            self.app._set_status("已取消，原本的聲紋沒有變動")
            self.on_exit()
            return
        if self.mode == "add_finger":
            if self.session_fids and not messagebox.askyesno(
                    "取消補登", "確定要取消嗎？\n這次新登錄的指紋會刪除，原本的資料不受影響。",
                    parent=self.root):
                return
            self._close()
            self._discard_data()
            self.app._set_status("已取消補登指紋")
            self.on_exit()
            return
        if self.phase == "done":
            self._go_menu()
            return
        if self.pid is None:
            self._close()
            self.app._show_menu()
            return
        if not messagebox.askyesno("取消註冊",
                                   "確定要取消嗎？\n這次錄下的指紋、照片和聲音都會刪除。",
                                   parent=self.root):
            return
        self._close()
        self._discard_data()
        self.app._set_status("已取消註冊，資料已刪除")
        self.app._show_menu()

    def abort(self):
        """視窗被直接關閉時呼叫：未完成的註冊一律刪除"""
        unfinished = self.phase != "done" and self.pid is not None
        self._close()
        if unfinished:
            self._discard_data(sync=True)
