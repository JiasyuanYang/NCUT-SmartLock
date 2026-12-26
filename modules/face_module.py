"""
人臉模組 v2：SCRFD 偵測 + ArcFace 辨識（InsightFace buffalo_l 模型，onnxruntime 執行）

和舊版（dlib / face_recognition）的差別：
1. 辨識模型：dlib ResNet（128 維，LFW 99.38%）→ ArcFace R50（512 維，LFW 99.8%）
   ArcFace 用 WebFace600K 訓練（60 萬人、含大量亞洲臉），dlib 的訓練資料以西方臉為主，
   在亞洲臉之間比較容易混淆
2. 對齊：用 5 個特徵點（雙眼、鼻尖、嘴角）把臉轉正成 112×112 再辨識，側臉、歪頭更穩
3. 比對：每人保留全部照片的向量（不再平均成一個），取最像的 3 張平均
4. 偵測器與辨識模型都可以在任何執行緒使用，攝影機可以提早在背景開啟
5. 戴口罩也能辨識（不用拍新照片）：
   - 註冊照片轉正後，在臉的下半部蓋上一塊「標準口罩」（灰色），另存一組口罩版向量
   - 驗證時一般比對沒過，就把鏡頭裡的臉也蓋上同一塊標準口罩再比一次
   - 兩邊被遮的部分完全一樣，等於只比較眼睛、眉毛、額頭；用較嚴的門檻＋和第二名要拉開差距

模型檔（執行 download_models.py 自動下載）：
  models/det_10g.onnx     SCRFD 人臉偵測（含 5 個特徵點）
  models/w600k_r50.onnx   ArcFace 辨識
"""
import os
import glob
import pickle
import threading
import time
import traceback

import cv2
import numpy as np

# ========== 參數 ==========
MODEL_DIR = "models"
DET_MODEL = os.path.join(MODEL_DIR, "det_10g.onnx")
REC_MODEL = os.path.join(MODEL_DIR, "w600k_r50.onnx")

# 註冊引導用的 MediaPipe 模型（enroll_module 會讀這兩個名稱）
MODEL_PATH = "blaze_face_short_range.tflite"
LOAD_CONFIDENCE = 0.5

FACE_THRESHOLD = 0.45      # ArcFace 餘弦相似度門檻（舊版 dlib 是距離 0.47，兩者不能直接比）
FACE_MASK_THRESHOLD = 0.50 # 口罩模式門檻（只看上半臉，資訊較少，所以比一般門檻嚴）
MASK_MARGIN = 0.10         # 口罩模式：第一名要比第二名高出多少才算數
TOP_K = 3                  # 取最像的幾張照片平均
DET_THRESHOLD = 0.5        # 偵測信心值
DET_SIZE = 640             # 偵測輸入大小（註冊照片）
DET_SIZE_LIVE = 320        # 即時畫面用較小的輸入，快 4 倍，近距離的臉準確度一樣
MIN_FACE_PX = 60           # 臉太小（離太遠）不辨識

DATA_DIR = "data"
CACHE_FILE = "encodings_cache.pkl"
ENGINE = "arcface_r50_v2_mask"  # 快取版本；改版時舊快取會自動重建（v2 加入口罩向量）

PREFERRED_CAMERA = "HD Webcam"
SKIP_CAMERAS = ("OBS Virtual",)

# ArcFace 標準 5 點位置（112×112）
ARCFACE_DST = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                        [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)

# 標準口罩的範圍（轉正後 112×112 的座標）：從眼睛下方蓋到下巴，眼睛眉毛保持完整
MASK_POLY = np.array([(14, 62), (34, 57), (56, 55), (78, 57), (98, 62), (100, 84), (90, 104),
                      (72, 113), (40, 113), (22, 104), (12, 84)], dtype=np.int32)
MASK_COLOR = (128, 128, 128)   # 灰色：ArcFace 正規化後接近 0，等於「這裡沒有資訊」

_det = None
_rec = None
_masked = {}               # person_id -> N×512 口罩版向量
_model_lock = threading.Lock()
_cam_index = None
_cap = None
_cap_index = None
_cap_lock = threading.RLock()     # 同一時間只有一個地方能開／讀攝影機
_cam_names = None


# ========== 模型 ==========
def _session(path):
    import onnxruntime as ort
    if not os.path.exists(path):
        raise FileNotFoundError(f"找不到模型檔 {path}，請先執行 download_models.py")
    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    opt = ort.SessionOptions()
    opt.log_severity_level = 3
    return ort.InferenceSession(path, sess_options=opt, providers=providers)


def init_detector():
    """載入偵測與辨識模型（可重複呼叫，只會載入一次）"""
    global _det, _rec
    with _model_lock:
        if _det is None:
            _det = _session(DET_MODEL)
        if _rec is None:
            _rec = _session(REC_MODEL)
    return True


# ========== SCRFD 偵測 ==========
_anchor_cache = {}


def _anchors(h, w, stride):
    key = (h, w, stride)
    if key not in _anchor_cache:
        c = np.stack(np.mgrid[:h, :w][::-1], axis=-1).astype(np.float32)
        c = (c * stride).reshape(-1, 2)
        _anchor_cache[key] = np.stack([c, c], axis=1).reshape(-1, 2)   # 每點 2 個 anchor
    return _anchor_cache[key]


def _nms(dets, th=0.4):
    x1, y1, x2, y2, s = dets.T
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = s.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0, xx2 - xx1 + 1) * np.maximum(0, yy2 - yy1 + 1)
        order = order[1:][inter / (areas[i] + areas[order[1:]] - inter) <= th]
    return keep


def detect_faces(img_bgr, size=DET_SIZE):
    """回傳 [(box[x1,y1,x2,y2], score, kps 5×2)]，依臉的大小排序（大的在前）"""
    init_detector()
    h, w = img_bgr.shape[:2]
    scale = size / max(h, w)
    nh, nw = int(round(h * scale)), int(round(w * scale))
    canvas = np.zeros((size, size, 3), dtype=np.uint8)
    canvas[:nh, :nw] = cv2.resize(img_bgr, (nw, nh))
    blob = cv2.dnn.blobFromImage(canvas, 1.0 / 128, (size, size), (127.5, 127.5, 127.5),
                                 swapRB=True)
    outs = _det.run(None, {_det.get_inputs()[0].name: blob})
    outs = [o[0] if o.ndim == 3 else o for o in outs]

    boxes, scores, kpss = [], [], []
    for i, stride in enumerate((8, 16, 32)):
        sc = outs[i].reshape(-1)
        bb = outs[i + 3].reshape(-1, 4) * stride
        kp = outs[i + 6].reshape(-1, 10) * stride
        ac = _anchors(size // stride, size // stride, stride)
        idx = np.where(sc >= DET_THRESHOLD)[0]
        if not len(idx):
            continue
        a = ac[idx]
        b = bb[idx]
        boxes.append(np.stack([a[:, 0] - b[:, 0], a[:, 1] - b[:, 1],
                               a[:, 0] + b[:, 2], a[:, 1] + b[:, 3]], axis=1))
        k = kp[idx].reshape(-1, 5, 2) + a[:, None, :]
        kpss.append(k)
        scores.append(sc[idx])
    if not boxes:
        return []
    boxes = np.vstack(boxes) / scale
    kpss = np.vstack(kpss) / scale
    scores = np.concatenate(scores)
    keep = _nms(np.hstack([boxes, scores[:, None]]))
    faces = [(boxes[i], float(scores[i]), kpss[i]) for i in keep]
    faces.sort(key=lambda f: -(f[0][2] - f[0][0]) * (f[0][3] - f[0][1]))
    return faces


# ========== ArcFace 辨識 ==========
def align(img_bgr, kps):
    m, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), ARCFACE_DST, method=cv2.LMEDS)
    if m is None:
        return None
    return cv2.warpAffine(img_bgr, m, (112, 112), borderValue=0)


def embed_aligned(face112):
    init_detector()
    blob = cv2.dnn.blobFromImage(face112, 1.0 / 127.5, (112, 112), (127.5, 127.5, 127.5),
                                 swapRB=True)
    e = _rec.run(None, {_rec.get_inputs()[0].name: blob})[0][0]
    return e / np.linalg.norm(e)


def apply_mask(face112):
    """在轉正後的臉蓋上標準口罩"""
    out = face112.copy()
    cv2.fillPoly(out, [MASK_POLY], MASK_COLOR)
    return out


def embed_largest(img_bgr, size=DET_SIZE):
    """畫面中最大的那張臉 → (512 維向量, box, kps)；沒有臉回傳 (None, None, None)"""
    faces = detect_faces(img_bgr, size)
    if not faces:
        return None, None, None
    box, _, kps = faces[0]
    face = align(img_bgr, kps)
    if face is None:
        return None, None, None
    return embed_aligned(face), box, kps


# ========== 已註冊的人 ==========
def _face_files():
    return sorted(glob.glob(os.path.join(DATA_DIR, "*", "faces", "*.jpg")) +
                  glob.glob(os.path.join(DATA_DIR, "*", "faces", "*.png")))


def _faces_signature():
    sig = []
    for p in _face_files():
        try:
            st = os.stat(p)
            sig.append((p.replace("\\", "/"), int(st.st_mtime), st.st_size))
        except OSError:
            pass
    return (ENGINE, tuple(sig))


def save_cache(known):
    try:
        masked = {k: v for k, v in _masked.items() if k in known}
        with open(CACHE_FILE, "wb") as f:
            pickle.dump({"engine": ENGINE, "signature": _faces_signature(), "known": known,
                         "masked": masked}, f)
    except Exception as e:
        print(f"人臉快取寫入失敗（不影響使用）：{e}")


def compute_person(person_id):
    """算出某人所有照片的向量 → N×512 陣列（沒有有效照片回傳 None）
    同時算好口罩版向量，存在 _masked[person_id]"""
    folder = os.path.join(DATA_DIR, person_id, "faces")
    embs, membs = [], []
    for p in sorted(glob.glob(os.path.join(folder, "*.jpg")) +
                    glob.glob(os.path.join(folder, "*.png"))):
        img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)  # 支援中文路徑
        if img is None:
            continue
        faces = detect_faces(img)
        face = align(img, faces[0][2]) if faces else None
        if face is None:
            print(f"[略過] 偵測不到臉：{p}")
            continue
        embs.append(embed_aligned(face))
        membs.append(embed_aligned(apply_mask(face)))
    if not embs:
        _masked.pop(person_id, None)
        return None
    _masked[person_id] = np.array(membs)
    return np.array(embs)


def load_known_people(force_rebuild=False):
    """回傳 {person_id: N×512 陣列}。照片沒變就直接讀快取"""
    init_detector()
    sig = _faces_signature()
    if not force_rebuild and os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "rb") as f:
                data = pickle.load(f)
            if data.get("engine") == ENGINE and data.get("signature") == sig:
                print(f"人臉快取：{len(data['known'])} 人")
                _masked.clear()
                _masked.update(data.get("masked", {}))
                return data["known"]
        except Exception:
            pass

    print("人臉向量重建中（換了模型或照片有變動，含口罩版）…")
    known = {}
    _masked.clear()
    pids = sorted(d for d in os.listdir(DATA_DIR)
                  if os.path.isdir(os.path.join(DATA_DIR, d, "faces"))) \
        if os.path.isdir(DATA_DIR) else []
    for pid in pids:
        embs = compute_person(pid)
        if embs is not None:
            known[pid] = embs
            print(f"  {pid}：{len(embs)} 張")
    save_cache(known)
    return known


def update_person(person_id, known):
    """只重算一個人（註冊、補拍後用），回傳 (新的 known, 有效照片數)"""
    known = dict(known)
    embs = compute_person(person_id)
    if embs is not None:
        known[person_id] = embs
    else:
        known.pop(person_id, None)
    save_cache(known)
    return known, 0 if embs is None else len(embs)


def remove_person(person_id, known):
    known = dict(known)
    known.pop(person_id, None)
    _masked.pop(person_id, None)
    save_cache(known)
    return known


def score_people(emb, known, bank=None):
    """回傳 [(person_id, 分數)]，由高到低。bank：比對用的向量庫（預設 known；口罩模式用 _masked）"""
    out = []
    bank = known if bank is None else {k: v for k, v in bank.items() if k in known}
    for pid, embs in bank.items():
        embs = np.atleast_2d(embs)
        if embs.shape[1] != emb.shape[0]:
            continue                      # 舊版快取（dlib 128 維），跳過
        sims = np.sort(embs @ emb)[::-1]
        out.append((pid, float(np.mean(sims[:min(TOP_K, len(sims))]))))
    out.sort(key=lambda x: -x[1])
    return out


# ========== 攝影機 ==========
def list_cameras():
    """回傳 {編號: 名稱}（Windows 用 DirectShow 名稱）"""
    global _cam_names
    if _cam_names is not None:
        return dict(_cam_names)
    names = {}
    try:
        from pygrabber.dshow_graph import FilterGraph
        names = dict(enumerate(FilterGraph().get_input_devices()))
    except Exception:
        for i in range(3):
            cap = cv2.VideoCapture(i)
            if cap.isOpened():
                names[i] = f"攝影機 {i}"
            cap.release()
    if names:
        _cam_names = names            # 找不到時不記住，下次再找（可能剛插上）
    print("偵測到的攝影機：", names)
    return dict(names)


def _open(index):
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(index)
    if not cap.isOpened():
        cap.release()
        return None
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def _has_image(cap, tries=8):
    """虛擬攝影機沒開時會給全黑畫面"""
    for _ in range(tries):
        ret, frame = cap.read()
        if ret and frame is not None and frame.mean() > 8:
            return True
    return False


def find_camera(keep_open=False):
    """依序試每一台攝影機，找到有畫面的那台。keep_open=True 時直接留著用，不用再開一次"""
    global _cap, _cap_index
    names = list_cameras()
    order = [i for i, n in names.items() if PREFERRED_CAMERA.lower() in n.lower()]
    order += [i for i, n in names.items()
              if i not in order and not any(s.lower() in n.lower() for s in SKIP_CAMERAS)]
    order += [i for i in names if i not in order]
    for i in order or [0]:
        cap = _open(i)
        if cap is None:
            continue
        ok = _has_image(cap)
        if ok and keep_open:
            if _cap is not None:
                _cap.release()
            _cap, _cap_index = cap, i
        else:
            cap.release()
        if ok:
            print(f"使用攝影機 {i}：{names.get(i, '')}")
            return i
    return None


def set_camera(index):
    """index=None 代表自動偵測（真的要用時才偵測，開機不浪費時間）"""
    global _cam_index
    _cam_index = index


def get_camera():
    global _cam_index
    with _cap_lock:
        if _cam_index is None:
            _cam_index = find_camera()
        return _cam_index


def open_camera(index=None):
    """開啟攝影機；已經被 preopen_camera 開好就直接用"""
    global _cap, _cap_index, _cam_index
    with _cap_lock:
        if index is None and _cam_index is None:
            _cam_index = find_camera(keep_open=True)    # 找到的那台直接留著用
        index = _cam_index if index is None else index
        if index is None:
            return False
        if _cap is not None and _cap_index == index and _cap.isOpened():
            return True
        if _cap is not None:
            _cap.release()
        _cap = _open(index)
        _cap_index = index if _cap is not None else None
        return _cap is not None


def preopen_camera():
    """在背景先把攝影機打開（例如驗證指紋時），進入人臉關就不用等"""
    def work():
        try:
            open_camera()
            with _cap_lock:
                if _cap is not None:
                    for _ in range(3):          # 丟掉剛開機的暗畫面
                        _cap.read()
        except Exception:
            traceback.print_exc()
    threading.Thread(target=work, daemon=True).start()


def take_camera(index):
    """把已經開好的攝影機「交給」呼叫的人（註冊頁用），之後由對方負責 release。
    正在背景開啟中會等它開好；編號不同或沒開回傳 None"""
    global _cap, _cap_index
    with _cap_lock:
        if _cap is not None and _cap.isOpened() and (index is None or _cap_index == index):
            cap, _cap, _cap_index = _cap, None, None
            return cap
    return None


def preopen_index(index):
    """在背景打開指定編號的攝影機並丟掉開頭的暗畫面（註冊時，按指紋的同時先熱機）"""
    def work():
        try:
            t = time.time()
            if open_camera(index):
                with _cap_lock:
                    if _cap is not None:
                        for _ in range(5):
                            _cap.read()
                print(f"[攝影機] 背景熱機完成 {time.time() - t:.1f} 秒")
        except Exception:
            traceback.print_exc()
    threading.Thread(target=work, daemon=True).start()


def close_camera():
    global _cap, _cap_index
    with _cap_lock:
        if _cap is not None:
            _cap.release()
        _cap, _cap_index = None, None


def read_frame():
    with _cap_lock:
        if _cap is None:
            return None
        ret, frame = _cap.read()
    return frame if ret else None


# ========== 每一幀的辨識 ==========
def process_frame(known):
    """讀一幀並辨識。回傳 (顯示用影像BGR(已鏡像), result 或 None)
    result = {is_known, person, score, second}"""
    frame = read_frame()
    if frame is None:
        return None, None
    h, w = frame.shape[:2]
    disp = cv2.flip(frame, 1)

    faces = detect_faces(frame, DET_SIZE_LIVE)
    if not faces:
        return disp, None
    box, _, kps = faces[0]
    x1, y1, x2, y2 = box.astype(int)
    if x2 - x1 < MIN_FACE_PX:
        cv2.rectangle(disp, (w - x2, y1), (w - x1, y2), (0, 200, 255), 2)
        return disp, {"is_known": False, "person": None, "score": 0.0, "second": 0.0,
                      "msg": "請靠近一點"}

    face = align(frame, kps)
    if face is None:
        return disp, None
    ranking = score_people(embed_aligned(face), known)
    best_pid, best = ranking[0] if ranking else (None, 0.0)
    second = ranking[1][1] if len(ranking) > 1 else 0.0
    is_known = best >= FACE_THRESHOLD
    masked = False

    # 一般比對沒過：試試口罩模式（兩邊都蓋上同樣的標準口罩，只比上半臉）
    if not is_known and _masked:
        mrank = score_people(embed_aligned(apply_mask(face)), known, _masked)
        if mrank:
            m_pid, m_best = mrank[0]
            m_second = mrank[1][1] if len(mrank) > 1 else 0.0
            if m_best >= FACE_MASK_THRESHOLD and m_best - m_second >= MASK_MARGIN:
                best_pid, best, second, is_known, masked = m_pid, m_best, m_second, True, True

    color = (0, 220, 0) if is_known else (0, 0, 255)
    cv2.rectangle(disp, (w - x2, y1), (w - x1, y2), color, 2)
    label = f"{best:.2f}" + (" MASK" if masked else "")
    cv2.putText(disp, label, (w - x2, max(20, y1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
    return disp, {"is_known": is_known, "person": best_pid if is_known else None,
                  "score": best, "second": second, "best_pid": best_pid, "masked": masked}


if __name__ == "__main__":
    known = load_known_people()
    print("已註冊：", {k: len(v) for k, v in known.items()})
    if not open_camera():
        print("攝影機開不起來")
    else:
        print("按 q 離開")
        while True:
            t = time.time()
            disp, r = process_frame(known)
            if disp is None:
                continue
            cv2.putText(disp, f"{(time.time() - t) * 1000:.0f} ms", (10, 25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            if r:
                print(f"{r.get('best_pid')} {r['score']:.3f}（第二名 {r['second']:.3f}）",
                      "✓" if r["is_known"] else "✗", "口罩模式" if r.get("masked") else "")
            cv2.imshow("face_module test", disp)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
        close_camera()
        cv2.destroyAllWindows()
