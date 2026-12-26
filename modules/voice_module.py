"""
聲音模組：暗號（Vosk）＋ 聲紋（ECAPA-TDNN，備用 Resemblyzer）

v3 改進（同性別聲音分辨不夠強）：
- 聲紋模型換成 SpeechBrain ECAPA-TDNN（2020，VoxCeleb1 錯誤率約 0.8%），
  比 Resemblyzer（2019，GE2E，錯誤率約 4～5%）分辨相近聲音的能力強很多
- 沒裝 speechbrain 時自動退回 Resemblyzer，系統照常運作
- 錄音說完自動停止（偵測到說話後安靜 0.7 秒），不用等滿 4 秒

v2 改進（降低「本人被拒」）：
1. 驗證改唸較長的句子（VERIFY_PHRASE），聲紋模型拿到的資料更多、分數更穩
2. 逐句比對：跟註冊時的每一句各自比，取最像的 TOP_K 句平均（不再只跟平均聲紋比）
3. 錄音品質檢查：說話太短 / 環境太吵 → 直接提示重錄，不算失敗次數
4. 可選降噪（noisereduce），註冊樣本和驗證錄音用同一套處理，避免不一致
5. 自適應學習：每次三關全過，把這次的錄音加入樣本（最多 MAX_AUTO 筆，舊的自動淘汰），
   系統會越用越認得你在不同環境的聲音
門檻、降噪、比對方式可由 voice_calibrate.py 校準後寫入 config.json
"""
import os
import json
import time
import pickle
import traceback

import numpy as np
import sounddevice as sd
import soundfile as sf

try:
    from modules import config_module
except ImportError:
    import config_module

# ========== 參數 ==========
VOSK_MODEL = "vosk-model-small-cn-0.22"
SAMPLE_RATE = 16000
RECORD_SECONDS = 5         # 錄音上限（說完會自動提早停止）
AUTO_STOP_SILENCE = 0.7    # 說完後安靜多久自動停止（秒）
MIN_RECORD_SEC = 1.5       # 至少錄多久
PASSWORD = "REPLACE_VOICE_PHRASE"
VERIFY_PHRASE = "我是本人，請幫我開門"      # 驗證時要唸的句子（和註冊第 2 句相同）
PREFERRED_MIC = "Microphone Array"

# 以下是預設值，config.json 有校準結果時以校準結果為準
ENGINE = "ecapa"           # "ecapa"（推薦）或 "resemblyzer"
# 兩個模型的分數尺度不同，門檻要分開設（ECAPA 的分數普遍比較低，不同人常在 0.3 以下）
# 2026-12-05 依實測調整：重錄（含數字句）後本人正常 0.64～0.75、怪聲怪調 0.51、另一位使用者 0.17～0.24
THRESHOLDS = {"ecapa": 0.55, "resemblyzer": 0.70}
DENOISE = False            # 是否降噪
SCORE_MODE = "topk"        # "topk"：逐句比對取前幾名平均；"mean"：舊版，跟平均聲紋比
ECAPA_SOURCE = "speechbrain/spkrec-ecapa-voxceleb"
ECAPA_DIR = os.path.join("models", "spkrec-ecapa-voxceleb")

TOP_K = 3                  # 取最像的幾句平均
MIN_SPEECH_SEC = 1.0       # 有效說話時間下限（秒）
MIN_SNR_DB = 8.0           # 說話音量要比背景雜音大多少（dB）
MAX_AUTO = 10              # 自適應樣本最多保留幾筆
# ---- 固定麥克風的前處理（2026-12-05）----
HPF_HZ = 80                # 濾掉 80Hz 以下：桌面震動、敲桌子、冷氣低頻聲（說話的聲音在 100Hz 以上）
VAD_PAD_SEC = 0.15         # 去靜音時，每段說話前後多留一點，避免字頭字尾被切掉
CLIP_LEVEL = 0.98          # 超過這個音量算「破音」的取樣點
CLIP_RATIO_MAX = 0.002     # 破音的取樣點超過 0.2% 才算破音（偶爾一兩個爆音不算）
EMBED_VERSION = "v4"       # 前處理改了就換版本號，所有人的聲紋會自動用新方法重算
# ---- 防冒充（2026-11-29 加入）----
# 以前：分數用「註冊錄音＋自適應錄音」一起取最像的 3 筆。自適應錄音全是驗證時唸的
#       「我是本人，請幫我開門＋數字」，內容和麥克風都跟驗證一模一樣，
#       別人唸同一句話分數也會被拉高；只要別人過一次，他的聲音還會被加進你的樣本。
# 現在：
#   1. 判斷以「註冊錄音」為準，自適應錄音最多只能幫忙補 ADAPT_HELP 分
#   2. 要比註冊錄音的門檻高出 ADAPT_ADMIT_MARGIN 才加入自適應樣本（避免把別人的聲音學進去）
#   3. 聲音如果跟「其他已註冊的人」一樣像（差不到 OTHER_MARGIN），直接拒絕
#   4. 自適應樣本改存 auto_v2，舊的 auto 資料夾（可能混到別人的聲音）不再使用
AUTO_SUBDIR = "auto_v2"
ADAPT_HELP = 0.03
ADAPT_ADMIT_MARGIN = 0.08
OTHER_MARGIN = 0.05

DATA_DIR = "data"
CACHE_NAME = "voice_embeds.pkl"

S2T = str.maketrans("开门锁请帮这说进们来话对还没时会过让", "開門鎖請幫這說進們來話對還沒時會過讓")
GRAMMAR = ["开 门", "[unk]"]

_vosk_model = None
_encoder = None            # Resemblyzer
_ecapa = None              # SpeechBrain ECAPA
_mic_index = None
_mic_name = None           # 用名稱記住麥克風：插拔裝置後編號會變，名稱不會


class MicError(Exception):
    """麥克風無法使用（裝置被拔掉、編號跑掉等）"""
_settings = {"engine": ENGINE, "threshold": THRESHOLDS[ENGINE], "denoise": DENOISE,
             "mode": SCORE_MODE, "thresholds": dict(THRESHOLDS)}
_warned = {}
_mem_cache = {}            # person_id -> {"key": ..., "files": {rel: (mtime, emb)}}


# ========== 設定 ==========
def load_settings():
    """從 config.json 讀取校準結果"""
    try:
        cfg = config_module.load_config()
    except Exception:
        cfg = {}
    th = dict(THRESHOLDS)
    if "voice_threshold" in cfg:                    # 舊版校準結果（Resemblyzer）
        th["resemblyzer"] = float(cfg["voice_threshold"])
    th.update({k: float(v) for k, v in cfg.get("voice_thresholds", {}).items()})
    _settings["thresholds"] = th
    _settings["engine"] = cfg.get("voice_engine", ENGINE)
    _settings["denoise"] = bool(cfg.get("voice_denoise", DENOISE))
    _settings["mode"] = cfg.get("voice_mode", SCORE_MODE)
    _settings["threshold"] = th.get(_settings["engine"], 0.5)
    return dict(_settings)


def _use_engine(engine):
    _settings["engine"] = engine
    _settings["threshold"] = _settings["thresholds"].get(engine, 0.5)


def get_settings():
    return dict(_settings)


# ========== 麥克風 ==========
def list_microphones():
    """回傳 [(編號, 名稱)]，只列預設音訊介面（Windows 為 MME）的輸入裝置，避免重複"""
    result, seen = [], set()
    try:
        default_api = sd.default.hostapi if sd.default.hostapi is not None else 0
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] <= 0 or d["hostapi"] != default_api:
                continue
            name = d["name"].strip()
            low = name.lower()
            if "mapper" in low or "主要音效擷取" in name or "primary sound" in low:
                continue
            if name in seen:
                continue
            seen.add(name)
            result.append((i, name))
    except Exception as e:
        print(f"列出麥克風失敗：{e}")
    return result


def _usable(idx):
    try:
        sd.check_input_settings(device=idx, samplerate=SAMPLE_RATE, channels=1)
        return True
    except Exception:
        return False


def find_microphone():
    """自動挑麥克風：名稱含 PREFERRED_MIC 優先，否則用系統預設"""
    mics = list_microphones()
    for i, name in mics:
        if PREFERRED_MIC.lower() in name.lower() and _usable(i):
            return i
    try:
        d = sd.default.device[0]
        if d is not None and d >= 0 and _usable(d):
            return d
    except Exception:
        pass
    for i, _ in mics:
        if _usable(i):
            return i
    return None


def _index_by_name(name):
    if not name:
        return None
    mics = list_microphones()
    for i, n in mics:                      # 完全相同
        if n == name and _usable(i):
            return i
    for i, n in mics:                      # 名稱被截斷或多了編號時，用包含比對
        if (name in n or n in name) and _usable(i):
            return i
    return None


def _device_name(index):
    try:
        return sd.query_devices(index)["name"].strip()
    except Exception:
        return None


def set_microphone(index, name=None):
    """index=None 代表自動偵測。有給 name 時優先用名稱找（編號可能已經變了）"""
    global _mic_index, _mic_name
    found = _index_by_name(name)
    if found is None and index is not None and _usable(index):
        found = index
    if found is None:
        found = find_microphone()
    _mic_index = found
    _mic_name = _device_name(found) if found is not None else None
    if name and _mic_name and name not in _mic_name and _mic_name not in name:
        print(f"[麥克風] 找不到「{name}」，改用「{_mic_name}」")
    return _mic_index


def get_microphone():
    global _mic_index, _mic_name
    if _mic_index is None:
        _mic_index = find_microphone()
        _mic_name = _device_name(_mic_index) if _mic_index is not None else None
    return _mic_index


def reset_audio():
    """重新清點音訊裝置（Windows 只在程式啟動時清點一次，插拔裝置後要重來）"""
    global _mic_index
    try:
        sd._terminate()
        sd._initialize()
    except Exception as e:
        print(f"[麥克風] 重新初始化失敗：{e}")
    name = _mic_name
    _mic_index = None
    set_microphone(None, name)
    print(f"[麥克風] 已重新偵測，使用：{_mic_index} {_mic_name}")
    return _mic_index


def record_audio(seconds=RECORD_SECONDS, auto_stop=True, silence=None):
    """錄音，回傳 float32 一維陣列（-1～1）。
    auto_stop：偵測到說話、之後安靜 AUTO_STOP_SILENCE 秒就提早停止
    麥克風出錯（例如插拔耳機後編號跑掉）會自動重新偵測再試一次"""
    try:
        return _record(seconds, auto_stop, silence)
    except Exception as e:
        print(f"[麥克風] 錄音失敗：{e}，重新偵測裝置後再試一次")
    if reset_audio() is None:
        raise MicError("找不到可用的麥克風")
    try:
        return _record(seconds, auto_stop, silence)
    except Exception as e:
        raise MicError(f"麥克風無法使用（{e}）")


def _record(seconds, auto_stop, silence=None):
    silence = AUTO_STOP_SILENCE if silence is None else silence
    if not auto_stop:
        audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1,
                       dtype="float32", device=get_microphone())
        sd.wait()
        return audio.flatten()

    import webrtcvad
    vad = webrtcvad.Vad(2)
    frame = int(SAMPLE_RATE * 0.03)                 # 30 ms
    chunks, speech, quiet = [], 0.0, 0.0
    total_frames = int(seconds / 0.03)
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                        blocksize=frame, device=get_microphone()) as stream:
        for n in range(total_frames):
            data, _ = stream.read(frame)
            x = data[:, 0].copy()
            chunks.append(x)
            pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes()
            try:
                is_speech = vad.is_speech(pcm, SAMPLE_RATE)
            except Exception:
                is_speech = False
            if is_speech:
                speech += 0.03
                quiet = 0.0
            elif speech > 0:
                quiet += 0.03
            elapsed = (n + 1) * 0.03
            if (speech >= MIN_SPEECH_SEC and quiet >= silence
                    and elapsed >= MIN_RECORD_SEC):
                break
    return np.concatenate(chunks) if chunks else np.zeros(0, np.float32)


def mic_test(seconds=3.0, device=None):
    """麥克風測試：錄 seconds 秒，回傳音量分析 dict
    level_db：說話時的音量（dBFS，-30～-12 最適合）、peak、clip（破音比例）、snr_db、speech_sec"""
    dev = get_microphone() if device is None else device
    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1,
                   dtype="float32", device=dev)
    sd.wait()
    audio = audio.flatten()
    info = analyze_quality(audio)
    frame = int(SAMPLE_RATE * 0.03)
    n = len(audio) // frame
    if n:
        e = np.array([np.mean(audio[i * frame:(i + 1) * frame] ** 2) for i in range(n)])
        loud = np.sort(e)[-max(1, n // 5):]                 # 最大聲的 20%：說話的部分
        info["level_db"] = float(10 * np.log10(max(np.mean(loud), 1e-10)))
    else:
        info["level_db"] = -100.0
    return info


def mic_advice(info):
    """依測試結果給建議，回傳 (等級 ok/warn/bad, 說明)"""
    lv = info["level_db"]
    if info["speech_sec"] < 0.5 or lv < -45:
        return "bad", "沒聽到說話：請在錄音時唸「我是本人，請幫我開門」，或確認選對麥克風"
    if info["clip"] > CLIP_RATIO_MAX:
        return "bad", (f"太大聲，有破音（{info['clip'] * 100:.1f}%）：把 Windows 麥克風音量調到 60～70%，"
                       f"或離麥克風 15～20 公分")
    if lv < -32:
        return "warn", "音量偏小：把 Windows 麥克風音量調高，或靠近一點（15～20 公分）"
    if lv > -10:
        return "warn", "音量偏大，接近破音：把 Windows 麥克風音量調低一點"
    if info["snr_db"] < 15:
        return "warn", "音量可以，但背景有點吵：關掉風扇或換安靜一點的地方"
    return "ok", "音量適中，可以直接使用 ✓"


# ========== 模型 ==========
def load_voice_models():
    global _vosk_model
    load_settings()
    if _vosk_model is None:
        from vosk import Model, SetLogLevel
        SetLogLevel(-1)
        _vosk_model = Model(VOSK_MODEL)
    if _settings["engine"] == "ecapa" and not _load_ecapa():
        print("[聲紋] ECAPA 載入失敗，改用 Resemblyzer")
        _use_engine("resemblyzer")
    if _settings["engine"] == "resemblyzer":
        _get_encoder()
    print(f"[聲紋] 引擎 {_settings['engine']}，門檻 {_settings['threshold']:.2f}，"
          f"比對 {_settings['mode']}，降噪 {'開' if _settings['denoise'] else '關'}")
    return _vosk_model, _settings["engine"]


def _get_encoder():
    global _encoder
    if _encoder is None:
        from resemblyzer import VoiceEncoder
        _encoder = VoiceEncoder(verbose=False)
    return _encoder


def _load_ecapa():
    """載入 SpeechBrain ECAPA-TDNN（第一次會從 HuggingFace 下載約 80MB）"""
    global _ecapa
    if _ecapa is not None:
        return True
    try:
        import torchaudio
        if not hasattr(torchaudio, "list_audio_backends"):      # torchaudio 2.9 以後移除了
            torchaudio.list_audio_backends = lambda: ["soundfile"]
        try:
            from speechbrain.inference.speaker import EncoderClassifier
        except ImportError:
            from speechbrain.pretrained import EncoderClassifier   # 舊版 speechbrain
        kw = dict(source=ECAPA_SOURCE, savedir=ECAPA_DIR, run_opts={"device": "cpu"})
        try:
            from speechbrain.utils.fetching import LocalStrategy
            kw["local_strategy"] = LocalStrategy.COPY   # Windows 不能建捷徑（symlink）
        except ImportError:
            pass
        _ecapa = EncoderClassifier.from_hparams(**kw)
        _ecapa.eval()
        return True
    except Exception as e:
        traceback.print_exc()
        print(f"[聲紋] ECAPA 無法使用：{e}")
        return False


def available_engines():
    out = []
    if _load_ecapa():
        out.append("ecapa")
    try:
        _get_encoder()
        out.append("resemblyzer")
    except Exception:
        pass
    return out


# ========== 錄音品質 ==========
def analyze_quality(audio):
    """用 webrtcvad 找出說話的片段。回傳 dict：speech_sec、snr_db、rms、peak"""
    import webrtcvad
    audio = np.asarray(audio, dtype=np.float32).flatten()
    info = {"speech_sec": 0.0, "snr_db": 0.0,
            "rms": float(np.sqrt(np.mean(audio ** 2))) if audio.size else 0.0,
            "peak": float(np.max(np.abs(audio))) if audio.size else 0.0,
            "clip": clip_ratio(audio)}
    if audio.size == 0:
        return info
    vad = webrtcvad.Vad(2)
    frame = int(SAMPLE_RATE * 0.03)                     # 30 ms
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    energies, n_speech = [], 0
    for s in range(0, len(pcm) - frame + 1, frame):
        chunk = pcm[s:s + frame]
        energies.append(float(np.mean((chunk.astype(np.float32) / 32768) ** 2)))
        try:
            n_speech += vad.is_speech(chunk.tobytes(), SAMPLE_RATE)
        except Exception:
            pass
    info["speech_sec"] = n_speech * 0.03
    if energies:
        # 背景雜音 = 最安靜的 10% 片段；說話音量 = 最大聲的 10% 片段
        # （不依賴 VAD 分類，雜音很大、VAD 把整段都當成說話時也能算對）
        nz = max(np.percentile(energies, 10), 1e-10)
        sp = max(np.percentile(energies, 90), 1e-10)
        info["snr_db"] = float(10 * np.log10(sp / nz))
    return info


def clip_ratio(audio):
    """破音的取樣點比例（0～1）"""
    audio = np.asarray(audio, dtype=np.float32).flatten()
    if audio.size == 0:
        return 0.0
    return float(np.mean(np.abs(audio) >= CLIP_LEVEL))


def quality_problem(info):
    """回傳問題描述；沒問題回傳 None"""
    if info["rms"] < 0.003 or info["speech_sec"] < 0.3:
        return "沒有聽到聲音，請靠近麥克風說話"
    if info.get("clip", 1.0 if info["peak"] >= 0.99 else 0.0) > CLIP_RATIO_MAX:
        return "聲音太大（破音），請離麥克風遠一點，或把 Windows 麥克風音量調低"
    if info["speech_sec"] < MIN_SPEECH_SEC:
        return f"句子太短，請完整唸出「{VERIFY_PHRASE}」"
    if info["snr_db"] < MIN_SNR_DB:
        return "環境太吵，請靠近麥克風、稍微大聲一點"
    return None


# ========== 暗號 ==========
def _normalize(text):
    return text.translate(S2T).replace(" ", "").replace("[unk]", "")


def check_passphrase(audio):
    """回傳 (是否命中, 辨識文字)"""
    from vosk import KaldiRecognizer
    rec = KaldiRecognizer(_vosk_model, SAMPLE_RATE, json.dumps(GRAMMAR, ensure_ascii=False))
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
    rec.AcceptWaveform(pcm)
    text = _normalize(json.loads(rec.FinalResult()).get("text", ""))
    return PASSWORD in text, text


# ========== 一次性驗證碼（Telegram）==========
# 只讓 Vosk 聽數字，其他字都當成 [unk]，數字辨識會準很多
DIGIT_WORDS = {"零": "0", "一": "1", "幺": "1", "二": "2", "两": "2", "三": "3", "四": "4",
               "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}
CODE_GRAMMAR = list(DIGIT_WORDS) + ["[unk]"]
CODE_PHRASE = "我是本人，請幫我開門"       # 驗證碼模式：先唸這句，再唸 4 位數字
CODE_RECORD_SECONDS = 8                   # 句子＋數字比較長
CODE_SILENCE = 1.2                        # 句子和數字中間停頓一下也不會被切掉


CODE_ALTERNATIVES = 5      # Vosk 同時給出前幾名的辨識結果
# 句子本身也放進文法：讓「我是本人，請幫我開門」被當成句子，不會被硬聽成數字、擠掉後面的數字
CODE_SENTENCE = "我 是 本 人 请 帮 我 开 门"
# 依序嘗試，前一種沒聽到正確數字才試下一種（多半第一種就過，不會變慢）
CODE_STRATEGIES = [
    ("數字", CODE_GRAMMAR),
    ("句子+數字", [CODE_SENTENCE] + list(DIGIT_WORDS) + ["[unk]"]),
    ("自由辨識", None),
]


def _digits_of(text):
    """把辨識文字裡的中文數字（一個字一個字）換成阿拉伯數字"""
    return "".join(DIGIT_WORDS[c] for c in text if c in DIGIT_WORDS)


def _recognize(pcm, grammar):
    """回傳前幾名候選文字"""
    from vosk import KaldiRecognizer
    if grammar is None:
        rec = KaldiRecognizer(_vosk_model, SAMPLE_RATE)
    else:
        rec = KaldiRecognizer(_vosk_model, SAMPLE_RATE, json.dumps(grammar, ensure_ascii=False))
    try:
        rec.SetMaxAlternatives(CODE_ALTERNATIVES)
    except Exception:
        pass
    rec.AcceptWaveform(pcm)
    res = json.loads(rec.FinalResult())
    return [a.get("text", "") for a in res.get("alternatives", [])] or [res.get("text", "")]


def check_code(audio, code, detail=None):
    """回傳 (是否唸對, 聽到的數字)。聽到的數字裡有連續這 4 碼就算對。
    三種辨識方式、每種看前 5 名候選，任何一個有正確的 4 碼就通過。
    （不會比較好猜：候選都是同一段聲音的不同聽法，亂唸的數字不會出現在裡面；聲紋也一樣要過）
    detail：傳入 dict 會填入每種方式聽到的結果（寫紀錄用）"""
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
    first = None
    for name, grammar in CODE_STRATEGIES:
        try:
            heard = [_digits_of(t) for t in _recognize(pcm, grammar)]
        except Exception as e:
            print(f"[驗證碼] {name} 辨識失敗：{e}")
            continue
        if first is None:
            first = heard[0] if heard else ""
        if detail is not None:
            detail[name] = "/".join(heard[:3])
        for d in heard:
            if code in d:
                if detail is not None:
                    detail["matched"] = name
                if name != CODE_STRATEGIES[0][0]:
                    print(f"[驗證碼] 用「{name}」才聽對：{heard[:3]}")
                return True, d
    return False, first or ""


# ========== 聲紋：嵌入向量 ==========
def _denoise(audio):
    try:
        import noisereduce as nr
        return nr.reduce_noise(y=audio, sr=SAMPLE_RATE, stationary=True,
                               prop_decrease=0.8).astype(np.float32)
    except ImportError:
        if not _warned.get("nr"):
            print("未安裝 noisereduce，略過降噪（pip install noisereduce）")
            _warned["nr"] = True
        return audio


_hpf_sos = {}


def _highpass(audio):
    """高通濾波：去掉 HPF_HZ 以下的低頻（桌上型麥克風常收到的震動、敲擊、冷氣聲）"""
    try:
        from scipy.signal import butter, sosfiltfilt
    except ImportError:
        return audio
    if "sos" not in _hpf_sos:
        _hpf_sos["sos"] = butter(4, HPF_HZ, btype="highpass", fs=SAMPLE_RATE, output="sos")
    if len(audio) < 64:
        return audio
    return sosfiltfilt(_hpf_sos["sos"], audio).astype(np.float32)


def _vad_trim(audio):
    """只留下說話的部分（webrtcvad），前後各多留 VAD_PAD_SEC；去掉開頭等待、句子中間的長停頓"""
    import webrtcvad
    vad = webrtcvad.Vad(2)
    frame = int(SAMPLE_RATE * 0.03)
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    n = len(pcm) // frame
    if n == 0:
        return audio
    flags = np.zeros(n, dtype=bool)
    for i in range(n):
        try:
            flags[i] = vad.is_speech(pcm[i * frame:(i + 1) * frame].tobytes(), SAMPLE_RATE)
        except Exception:
            pass
    if not flags.any():
        return audio
    pad = int(round(VAD_PAD_SEC / 0.03))
    keep = flags.copy()
    for i in np.flatnonzero(flags):
        keep[max(0, i - pad):i + pad + 1] = True
    idx = np.flatnonzero(keep)
    return np.concatenate([audio[i * frame:(i + 1) * frame] for i in idx])


def _trim(audio):
    """聲紋前處理（註冊和驗證用同一套，兩個引擎共用）：
    1. 高通濾波去低頻  2. 只留說話的部分  3. 音量標準化（每次說話大小聲不同也沒關係）"""
    audio = np.asarray(audio, dtype=np.float32).flatten()
    audio = audio - float(np.mean(audio)) if audio.size else audio     # 去掉直流偏移
    audio = _highpass(audio)
    speech = _vad_trim(audio)
    if len(speech) >= SAMPLE_RATE * 0.8:          # 去靜音後太短（偵測失敗）就用整段
        audio = speech
    rms = float(np.sqrt(np.mean(audio ** 2))) if audio.size else 0.0
    if rms > 1e-5:
        audio = np.clip(audio * (0.05 / rms), -1.0, 1.0).astype(np.float32)
    return audio


def embed_audio(audio, sr=SAMPLE_RATE, denoise=None, engine=None):
    """一段錄音 → 聲紋向量（已正規化；ECAPA 192 維，Resemblyzer 256 維）"""
    if denoise is None:
        denoise = _settings["denoise"]
    if engine is None:
        engine = _settings["engine"]
    audio = np.asarray(audio, dtype=np.float32).flatten()
    if sr != SAMPLE_RATE:
        import librosa
        audio = librosa.resample(audio, orig_sr=sr, target_sr=SAMPLE_RATE)
    if denoise:
        audio = _denoise(audio)
    wav = _trim(audio)
    if len(wav) < SAMPLE_RATE * 0.3:
        raise ValueError("有效語音太短")
    if engine == "ecapa":
        import torch
        if not _load_ecapa():
            raise RuntimeError("ECAPA 模型無法載入")
        with torch.no_grad():
            e = _ecapa.encode_batch(torch.from_numpy(np.ascontiguousarray(wav))[None])
        e = e.squeeze().cpu().numpy()
    else:
        e = _get_encoder().embed_utterance(wav)
    return e / np.linalg.norm(e)


def embed_file(path, denoise=None, engine=None):
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    return embed_audio(audio.mean(axis=1), sr, denoise, engine)


# ========== 聲紋：使用者樣本 ==========
def _voices_dir(pid):
    return os.path.join(DATA_DIR, pid, "voices")


def _auto_dir(pid):
    return os.path.join(_voices_dir(pid), AUTO_SUBDIR)


def _sample_files(pid):
    """註冊錄音 v_XX.wav ＋ 自適應錄音 auto/a_*.wav（相對路徑）"""
    out = []
    vdir = _voices_dir(pid)
    if os.path.isdir(vdir):
        out += sorted(f for f in os.listdir(vdir) if f.lower().endswith(".wav"))
    adir = _auto_dir(pid)
    if os.path.isdir(adir):
        out += sorted(os.path.join(AUTO_SUBDIR, f) for f in os.listdir(adir)
                      if f.lower().endswith(".wav"))
    return out


def _load_disk_cache(pid):
    path = os.path.join(DATA_DIR, pid, CACHE_NAME)
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                return pickle.load(f)
        except Exception:
            pass
    return None


def _save_disk_cache(pid, cache):
    try:
        with open(os.path.join(DATA_DIR, pid, CACHE_NAME), "wb") as f:
            pickle.dump(cache, f)
    except Exception as e:
        print(f"聲紋快取寫入失敗（不影響使用）：{e}")


def sample_embeddings(pid, denoise=None, engine=None):
    """回傳 (檔名清單, 向量陣列 N×D)。有快取時只計算新增或修改過的檔案
    快取依「引擎＋降噪」分開存，切換設定不用重算另一組"""
    if denoise is None:
        denoise = _settings["denoise"]
    if engine is None:
        engine = _settings["engine"]
    key = (EMBED_VERSION, engine, bool(denoise))
    store = _mem_cache.get(pid) or _load_disk_cache(pid) or {}
    if "sets" not in store:                     # 舊版快取格式
        store = {"sets": {}}
    cache = store["sets"].get(key) or {"key": key, "files": {}}

    vdir = _voices_dir(pid)
    files = _sample_files(pid)
    changed = False
    new_files = {}
    for rel in files:
        full = os.path.join(vdir, rel)
        mtime = os.path.getmtime(full)
        old = cache["files"].get(rel)
        if old and abs(old[0] - mtime) < 1e-6:
            new_files[rel] = old
            continue
        try:
            new_files[rel] = (mtime, embed_file(full, denoise, engine))
        except Exception as e:
            print(f"[聲紋略過] {pid}/{rel}：{e}")
            continue
        changed = True
    if set(new_files) != set(cache["files"]):
        changed = True
    cache["files"] = new_files
    store["sets"][key] = cache
    _mem_cache[pid] = store
    if changed:
        _save_disk_cache(pid, store)

    names = [r for r in files if r in new_files]
    embs = np.array([new_files[r][1] for r in names]) if names else np.zeros((0, 1))
    return names, embs


def invalidate(pid):
    """樣本被重錄或刪除時呼叫"""
    _mem_cache.pop(pid, None)
    path = os.path.join(DATA_DIR, pid, CACHE_NAME)
    if os.path.exists(path):
        os.remove(path)


def load_voiceprint(pid):
    """回傳這位使用者的聲紋資料（dict）；沒有註冊聲紋回傳 None"""
    try:
        names, embs = sample_embeddings(pid)
    except Exception:
        traceback.print_exc()
        names, embs = [], np.zeros((0, 1))
    if len(embs) == 0:
        # 只有舊版 voiceprint.npy、沒有錄音檔：維度和目前引擎相同才能用
        npy = os.path.join(DATA_DIR, pid, "voiceprint.npy")
        dim = {"ecapa": 192, "resemblyzer": 256}.get(_settings["engine"])
        if os.path.exists(npy):
            mean = np.load(npy)
            if mean.shape[-1] == dim:
                return {"pid": pid, "mean": mean / np.linalg.norm(mean),
                        "samples": None, "names": [], "engine": _settings["engine"]}
            print(f"[聲紋] {pid} 只有舊版聲紋檔、沒有錄音，請重新錄製聲紋")
        return None
    mean = embs.mean(axis=0)                # 用目前設定重新算平均，和驗證錄音處理方式一致
    mean = mean / np.linalg.norm(mean)
    is_auto = np.array([n.startswith(AUTO_SUBDIR) for n in names], dtype=bool)
    return {"pid": pid, "mean": mean, "samples": embs, "names": names,
            "enroll": embs[~is_auto], "auto": embs[is_auto],
            "engine": _settings["engine"]}


def prepare_all(pids):
    """啟動時預先算好所有人的樣本向量，第一次驗證才不會卡"""
    for pid in pids:
        try:
            sample_embeddings(pid)
        except Exception as e:
            print(f"[聲紋預載失敗] {pid}：{e}")


def score(emb, voiceprint, mode=None):
    """聲紋分數（0～1，越高越像）"""
    if mode is None:
        mode = _settings["mode"]
    if isinstance(voiceprint, np.ndarray):           # 相容舊版：直接給平均向量
        v = voiceprint / np.linalg.norm(voiceprint)
        return float(np.dot(emb, v))
    samples = voiceprint.get("samples")
    if mode == "topk" and samples is not None and len(samples):
        sims = np.sort(samples @ emb)[::-1]
        return float(np.mean(sims[:min(TOP_K, len(sims))]))
    return float(np.dot(emb, voiceprint["mean"]))


def _topk(samples, emb):
    if samples is None or len(samples) == 0:
        return None
    sims = np.sort(samples @ emb)[::-1]
    return float(np.mean(sims[:min(TOP_K, len(sims))]))


def _other_users(pid):
    """其他有註冊聲紋的使用者"""
    out = []
    if os.path.isdir(DATA_DIR):
        for d in sorted(os.listdir(DATA_DIR)):
            if d == pid:
                continue
            vdir = os.path.join(DATA_DIR, d, "voices")
            if os.path.isdir(vdir) and any(f.lower().endswith(".wav") for f in os.listdir(vdir)):
                out.append(d)
    return out


def _best_other(emb, pid):
    """這段聲音跟其他使用者（只看註冊錄音）最像的分數，回傳 (分數, 編號)"""
    best, who = None, ""
    for other in _other_users(pid):
        try:
            names, embs = sample_embeddings(other)
        except Exception:
            continue
        enroll = np.array([e for n, e in zip(names, embs) if not n.startswith("auto")])
        s = _topk(enroll, emb)
        if s is not None and (best is None or s > best):
            best, who = s, other
    return best, who


def voice_scores(audio, voiceprint):
    """回傳 dict：enroll（跟註冊錄音比）、all（含自適應）、other／other_pid（最像的其他人）"""
    emb = embed_audio(audio)
    if isinstance(voiceprint, np.ndarray) or voiceprint.get("enroll") is None:
        s = score(emb, voiceprint)                  # 舊格式：只有平均向量
        return {"enroll": s, "all": s, "other": None, "other_pid": ""}
    s_enroll = _topk(voiceprint["enroll"], emb)
    s_all = _topk(voiceprint["samples"], emb)
    if s_enroll is None:                            # 沒有註冊錄音（理論上不會發生）
        s_enroll = s_all
    other, other_pid = _best_other(emb, voiceprint.get("pid"))
    return {"enroll": s_enroll, "all": s_all, "other": other, "other_pid": other_pid}


def judge_voice(sc):
    """依分數判斷，回傳 (是否通過, 顯示用分數, 原因)"""
    th = _settings["threshold"]
    s_enroll, s_all = sc["enroll"], sc["all"]
    ok = s_enroll >= th or (s_enroll >= th - ADAPT_HELP and s_all >= th)
    if not ok:
        return False, s_enroll, f"聲紋不符（{s_enroll:.2f}，門檻 {th:.2f}）"
    if sc["other"] is not None and sc["other"] > s_enroll - OTHER_MARGIN:
        return False, s_enroll, (f"聲音跟其他使用者太像（{s_enroll:.2f} 對 {sc['other']:.2f}），"
                                 f"請本人再試一次")
    return True, s_enroll, ""


def check_voiceprint(audio, voiceprint):
    """回傳 (是否通過, 分數)"""
    sc = voice_scores(audio, voiceprint)
    ok, s, _ = judge_voice(sc)
    return ok, s


# ========== 自適應學習 ==========
def add_adaptive_sample(pid, audio, r=None):
    """三關全過後呼叫：把這次的錄音加入樣本，超過 MAX_AUTO 筆淘汰最舊的
    r：這次驗證的結果。跟「註冊錄音」比的分數夠高才加入，避免把冒充者的聲音學進去"""
    th = _settings["threshold"]
    s_enroll = (r or {}).get("s_enroll")
    if s_enroll is None or s_enroll < th + ADAPT_ADMIT_MARGIN:
        print(f"[聲紋] 這次不加入自適應樣本（註冊分數 {s_enroll}，需要 ≥ {th + ADAPT_ADMIT_MARGIN:.2f}）")
        return False
    try:
        adir = _auto_dir(pid)
        os.makedirs(adir, exist_ok=True)
        sf.write(os.path.join(adir, f"a_{time.strftime('%Y%m%d_%H%M%S')}.wav"),
                 np.asarray(audio, dtype=np.float32), SAMPLE_RATE)
        files = sorted(f for f in os.listdir(adir) if f.lower().endswith(".wav"))
        for old in files[:-MAX_AUTO]:
            os.remove(os.path.join(adir, old))
        sample_embeddings(pid)                 # 只會計算新的那一筆
        return True
    except Exception:
        traceback.print_exc()
        return False


# ========== 單次驗證 ==========
LOG_DIR = "logs"
LOG_FILE = os.path.join(LOG_DIR, "voice_log_v3.csv")
FAIL_DIR = os.path.join(LOG_DIR, "voice_fail")
KEEP_FAIL_CLIPS = 40


def _log_attempt(pid, code, r, audio):
    """每次聲音驗證都記一筆（logs/voice_log.csv），失敗的錄音另外存起來，方便找出原因"""
    try:
        os.makedirs(FAIL_DIR, exist_ok=True)
        new = not os.path.exists(LOG_FILE)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        result = "通過" if r["passed"] else ("品質" if r.get("quality") else
                                            "數字錯" if not r["phrase_ok"] else
                                            "像別人" if "其他使用者" in r.get("reason", "") else "聲紋低")
        with open(LOG_FILE, "a", encoding="utf-8-sig") as f:
            if new:
                f.write("時間,使用者,結果,驗證碼,聽到,聲紋分數(註冊),含自適應,最像的其他人,其他人分數,"
                        "門檻,錄音秒,說話秒,SNR,原因,通過方式,數字,句子+數字,自由辨識\n")
            fmt = lambda v: "" if v is None else f"{v:.3f}"
            reason = str(r.get("reason", "")).replace(",", "，")
            f.write(f"{stamp},{pid or ''},{result},{code or ''},{r.get('text', '')},"
                    f"{fmt(r.get('s_enroll'))},{fmt(r.get('s_all'))},{r.get('other_pid', '')},"
                    f"{fmt(r.get('s_other'))},{r.get('threshold', 0):.2f},"
                    f"{len(audio) / SAMPLE_RATE:.1f},{r.get('speech_sec', 0):.1f},"
                    f"{r.get('snr_db', 0):.0f},{reason},"
                    + ",".join(str(r.get("code_detail", {}).get(k, "")) for k in
                               ("matched", "數字", "句子+數字", "自由辨識")) + "\n")
        if not r["passed"] and audio is not None and len(audio):
            sf.write(os.path.join(FAIL_DIR, f"{stamp}_{pid or 'x'}_{result}_{code or ''}.wav"),
                     np.asarray(audio, dtype=np.float32), SAMPLE_RATE)
            clips = sorted(f for f in os.listdir(FAIL_DIR) if f.endswith(".wav"))
            for old in clips[:-KEEP_FAIL_CLIPS]:
                os.remove(os.path.join(FAIL_DIR, old))
    except Exception as e:
        print(f"[聲音] 紀錄寫入失敗：{e}")


def verify_once(audio, voiceprint, code=None, pid=None):
    r = _verify_once(audio, voiceprint, code)
    _log_attempt(pid, code, r, audio)
    return r


def _verify_once(audio, voiceprint, code=None):
    """code：Telegram 驗證碼；有給就改成比對數字，沒給就比對暗號「開門」
    回傳 dict：
    passed、phrase_ok、voice_ok、text、similarity、reason、
    quality（True = 錄音品質問題，不算失敗次數）"""
    r = {"passed": False, "phrase_ok": False, "voice_ok": False, "text": "",
         "similarity": 0.0, "reason": "", "quality": False,
         "threshold": _settings["threshold"]}
    info = analyze_quality(audio)
    r.update(speech_sec=info["speech_sec"], snr_db=info["snr_db"])
    problem = quality_problem(info)
    if problem:
        r.update(reason=problem, quality=True)
        return r

    if code:
        r["code_detail"] = {}
        r["phrase_ok"], r["text"] = check_code(audio, code, r["code_detail"])
    else:
        r["phrase_ok"], r["text"] = check_passphrase(audio)
    try:
        sc = voice_scores(audio, voiceprint)
    except ValueError:
        r.update(reason=f"句子太短，請完整唸出「{VERIFY_PHRASE}」", quality=True)
        return r
    r["voice_ok"], r["similarity"], voice_reason = judge_voice(sc)
    r.update(s_enroll=sc["enroll"], s_all=sc["all"], s_other=sc["other"],
             other_pid=sc["other_pid"])

    other = f"，最像的其他人 {sc['other_pid']} {sc['other']:.3f}" if sc["other"] is not None else ""
    print(f"[聲音] {_settings['engine']} 文字「{r['text']}」 註冊分數 {sc['enroll']:.3f}"
          f"（含自適應 {sc['all']:.3f}，門檻 {r['threshold']:.2f}{other}）"
          f"錄音 {len(audio) / SAMPLE_RATE:.1f}s 說話 {info['speech_sec']:.1f}s SNR {info['snr_db']:.0f}dB")
    if not r["phrase_ok"]:
        r["reason"] = (f"驗證碼不對（聽到「{r['text'] or '沒有數字'}」）" if code
                       else f"沒聽到暗號「{PASSWORD}」")
    elif not r["voice_ok"]:
        r["reason"] = voice_reason
    else:
        r["passed"] = True
    return r


if __name__ == "__main__":
    print("麥克風：", list_microphones(), "使用：", get_microphone())
    load_voice_models()
    print("設定：", get_settings())
    pid = input("要測試的使用者編號（例如 person_01）：").strip()
    vp = load_voiceprint(pid)
    if vp is None:
        print("這位使用者沒有聲紋")
    else:
        print(f"樣本數：{len(vp['samples'])}")
        while input(f"按 Enter 錄音，請唸「{VERIFY_PHRASE}」（輸入 q 離開）") != "q":
            print(verify_once(record_audio(), vp))
