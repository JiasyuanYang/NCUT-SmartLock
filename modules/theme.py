"""
介面主題：深色底＋橘色重點（參考資安產品官網的風格）
所有頁面共用這裡的顏色、按鈕樣式和向量圖示，改顏色只要改這個檔案。
"""
import os

# ========== 顏色 ==========
BG = "#0b0b0f"            # 背景
SURFACE = "#121217"       # 導覽列、狀態列
CARD = "#17171d"          # 卡片
CARD_HOVER = "#1f1f27"
BORDER = "#2a2a33"
ACCENT = "#24242c"        # 次要按鈕（深灰）
ACCENT_HOVER = "#30303a"
ORANGE = "#ff6b1a"        # 主要按鈕、重點色
ORANGE_HOVER = "#ff8a45"
ORANGE_DARK = "#3a1a08"   # 橘色光暈
GREEN = "#34d399"         # 成功
RED = "#f87171"           # 失敗
YELLOW = "#fbbf24"        # 進行中／提示
GRAY = "#8b8b97"          # 次要文字
WHITE = "#f4f4f6"         # 主要文字
BLACK = "#000000"

FONT = "Microsoft JhengHei"
ASSET_DIR = "assets"
LOGO_PATH = os.path.join(ASSET_DIR, "ncut_logo.png")

# 舊版程式把「綠底黑字」當主要按鈕，新主題一律換成橘底白字
_PRIMARY_ALIASES = {GREEN, "#4ade80"}


def _hover_color(bg):
    return {ORANGE: ORANGE_HOVER, ACCENT: ACCENT_HOVER, BG: CARD, CARD: CARD_HOVER,
            SURFACE: CARD, WHITE: "#d9d9de"}.get(bg, bg)


def style_button(b, primary=None):
    """把 tk.Button 套上新主題：扁平、滑鼠移上去變亮。回傳同一個按鈕。"""
    bg = b.cget("bg")
    fg = b.cget("fg")
    if primary or bg in _PRIMARY_ALIASES:
        bg, fg = ORANGE, WHITE
    hover = _hover_color(bg)
    b.config(bg=bg, fg=fg, activebackground=hover, activeforeground=fg,
             relief="flat", bd=0, highlightthickness=0, cursor="hand2")

    def enter(_):
        if str(b.cget("state")) != "disabled":
            b.config(bg=hover)

    def leave(_):
        b.config(bg=bg)
    b.bind("<Enter>", enter, add="+")
    b.bind("<Leave>", leave, add="+")
    return b


def round_rect(cv, x1, y1, x2, y2, r=16, **kw):
    """在 Canvas 畫圓角矩形"""
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


def load_logo(size):
    """讀取校徽（找不到檔案就回傳 None，不影響程式）"""
    try:
        from PIL import Image, ImageTk
        im = Image.open(LOGO_PATH).convert("RGBA").resize((size, size), Image.LANCZOS)
        return ImageTk.PhotoImage(im)
    except Exception:
        return None


# ========== 向量圖示（直接用 Canvas 畫，不用額外圖檔） ==========
def draw_icon(cv, kind, cx, cy, s=22, color=WHITE, width=2):
    """kind：finger / face / mic / send / wifi / chip / lock / user / gear"""
    w = width
    if kind == "finger":                      # 指紋：直立的同心橢圓弧，留一個缺口
        for i, k in enumerate((0.22, 0.46, 0.7, 0.94)):
            rx, ry = s * k * 0.78, s * k
            cv.create_arc(cx - rx, cy - ry, cx + rx, cy + ry, start=-60 + i * 8,
                          extent=300 - i * 16, style="arc", outline=color, width=w)
    elif kind == "face":                      # 人臉：臉框四角＋眼睛嘴巴
        L = s * 0.35
        for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            x, y = cx + sx * s, cy + sy * s
            cv.create_line(x, y, x - sx * L, y, fill=color, width=w)
            cv.create_line(x, y, x, y - sy * L, fill=color, width=w)
        cv.create_oval(cx - s * .38, cy - s * .3, cx - s * .22, cy - s * .14, fill=color, outline="")
        cv.create_oval(cx + s * .22, cy - s * .3, cx + s * .38, cy - s * .14, fill=color, outline="")
        cv.create_arc(cx - s * .4, cy - s * .2, cx + s * .4, cy + s * .45, start=200, extent=140,
                      style="arc", outline=color, width=w)
    elif kind == "mic":                       # 麥克風
        cv.create_rectangle(cx - s * .3, cy - s, cx + s * .3, cy + s * .2,
                            outline=color, width=w)
        cv.create_arc(cx - s * .6, cy - s * .6, cx + s * .6, cy + s * .55, start=180, extent=180,
                      style="arc", outline=color, width=w)
        cv.create_line(cx, cy + s * .55, cx, cy + s, fill=color, width=w)
        cv.create_line(cx - s * .4, cy + s, cx + s * .4, cy + s, fill=color, width=w)
    elif kind == "send":                      # 紙飛機（Telegram）
        cv.create_polygon(cx - s, cy - s * .1, cx + s, cy - s * .8, cx + s * .3, cy + s * .8,
                          cx - s * .05, cy + s * .2, outline=color, fill="", width=w)
        cv.create_line(cx - s * .05, cy + s * .2, cx + s, cy - s * .8, fill=color, width=w)
    elif kind == "wifi":
        for r in (s * .35, s * .7, s * 1.05):
            cv.create_arc(cx - r, cy - r + s * .5, cx + r, cy + r + s * .5, start=45, extent=90,
                          style="arc", outline=color, width=w)
        cv.create_oval(cx - 3, cy + s * .5 - 3, cx + 3, cy + s * .5 + 3, fill=color, outline="")
    elif kind == "chip":                      # ESP32 晶片
        cv.create_rectangle(cx - s * .6, cy - s * .6, cx + s * .6, cy + s * .6,
                            outline=color, width=w)
        cv.create_rectangle(cx - s * .25, cy - s * .25, cx + s * .25, cy + s * .25,
                            fill=color, outline="")
        for t in (-0.35, 0, 0.35):
            for a, b, c, d in ((-0.6, t, -0.95, t), (0.6, t, 0.95, t), (t, -0.6, t, -0.95), (t, 0.6, t, 0.95)):
                cv.create_line(cx + a * s, cy + b * s, cx + c * s, cy + d * s, fill=color, width=w)
    elif kind == "lock":
        cv.create_arc(cx - s * .5, cy - s, cx + s * .5, cy, start=0, extent=180,
                      style="arc", outline=color, width=w + 1)
        cv.create_line(cx - s * .5, cy - s * .5, cx - s * .5, cy - s * .1, fill=color, width=w + 1)
        cv.create_line(cx + s * .5, cy - s * .5, cx + s * .5, cy - s * .1, fill=color, width=w + 1)
        cv.create_rectangle(cx - s * .75, cy - s * .1, cx + s * .75, cy + s * .9,
                            fill=color, outline="")
        cv.create_oval(cx - s * .15, cy + s * .2, cx + s * .15, cy + s * .5, fill=BG, outline="")
    elif kind == "user":
        cv.create_oval(cx - s * .4, cy - s, cx + s * .4, cy - s * .2, outline=color, width=w)
        cv.create_arc(cx - s * .8, cy - s * .05, cx + s * .8, cy + s * 1.5, start=0, extent=180,
                      style="arc", outline=color, width=w)
    elif kind == "power":                     # 電源鍵：上方留缺口的圓＋一條直線
        cv.create_arc(cx - s, cy - s, cx + s, cy + s, start=120, extent=300, style="arc",
                      outline=color, width=w)
        cv.create_line(cx, cy - s * 1.1, cx, cy - s * 0.15, fill=color, width=w,
                       capstyle="round")
    elif kind == "gear":
        import math
        for k in range(8):
            a = k * math.pi / 4
            cv.create_line(cx + math.cos(a) * s * .55, cy + math.sin(a) * s * .55,
                           cx + math.cos(a) * s * .9, cy + math.sin(a) * s * .9,
                           fill=color, width=w + 2)
        cv.create_oval(cx - s * .6, cy - s * .6, cx + s * .6, cy + s * .6, outline=color, width=w)
        cv.create_oval(cx - s * .22, cy - s * .22, cx + s * .22, cy + s * .22, outline=color, width=w)


def draw_shield(cv, cx, cy, s, color=ORANGE, icon="lock"):
    """主視覺：橘色盾牌＋光暈＋中間的圖示（lock 鎖頭／power 電源鍵）"""
    for r, c in ((s * 1.9, "#160c06"), (s * 1.55, "#211007"), (s * 1.25, ORANGE_DARK)):
        cv.create_oval(cx - r, cy - r, cx + r, cy + r, fill=c, outline="")

    def shield(scale, fill, outline=""):
        k = s * scale
        pts = [cx, cy - k, cx + k * .85, cy - k * .65, cx + k * .78, cy + k * .2,
               cx, cy + k * 1.05, cx - k * .78, cy + k * .2, cx - k * .85, cy - k * .65]
        cv.create_polygon(pts, fill=fill, outline=outline, width=2, joinstyle="round")
    shield(1.0, "#c2410c")
    shield(0.9, color)
    shield(0.62, "#ff8f4d")
    if icon == "power":
        r = s * .36
        cv.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#b91c1c", outline=WHITE, width=2)
        draw_icon(cv, "power", cx, cy, r * .5, WHITE, width=4)
    else:
        draw_icon(cv, "lock", cx, cy + s * .02, s * .34, WHITE)


def node(cv, cx, cy, kind, size=46, active=False):
    """主視覺周圍的小方塊（圓角）＋圖示"""
    h = size / 2
    big = size >= 60
    round_rect(cv, cx - h, cy - h, cx + h, cy + h, r=18 if big else 12, fill=CARD,
               outline=ORANGE if active else BORDER, width=2 if big else 1)
    draw_icon(cv, kind, cx, cy, size * 0.27, ORANGE if active else "#d4d4da",
              width=3 if big else 2)
