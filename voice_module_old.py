"""
聲音模組：暗號辨識（Vosk）+ 聲紋驗證（Resemblyzer）
麥克風支援自動偵測與手動指定
對外提供：load_voice_models()、record_audio()、verify_once()
         list_microphones()、find_microphone()、set_microphone()
"""
import vosk
import sounddevice as sd
import numpy as np
import json
import os
from resemblyzer import VoiceEncoder, preprocess_wav
import soundfile as sf

# ========== 設定 ==========
VOSK_MODEL = "vosk-model-small-cn-0.22"
SAMPLE_RATE = 16000
RECORD_SECONDS = 4
DATA_DIR = "data"

PASSWORD = "REPLACE_VOICE_PHRASE"
VOICE_THRESHOLD = 0.72
PREFERRED_MIC = "Microphone Array"    # 優先使用的麥克風名稱關鍵字

S2T = {"开": "開", "门": "門", "芝": "芝", "麻": "麻",
       "请": "請", "进": "進", "你": "你", "好": "好"}
GRAMMAR = json.dumps(["开 门", "[unk]"], ensure_ascii=False)

# ========== 全域 ==========
_vosk_model = None
_encoder = None
_mic_index = None


# ========== 麥克風管理 ==========
def list_microphones():
    """列出可用的麥克風，回傳 [(編號, 名稱), ...]"""
    mics = []
    try:
        devices = sd.query_devices()
        for i, d in enumerate(devices):
            if d['max_input_channels'] > 0:
                mics.append((i, d['name']))
    except Exception as e:
        print(f"列出麥克風失敗：{e}")
    return mics


def find_microphone(preferred_name=PREFERRED_MIC):
    """依名稱優先找麥克風，回傳編號或 None"""
    mics = list_microphones()
    print("偵測到的麥克風：", mics)
    if not mics:
        return None

    for idx, name in mics:
        if preferred_name.lower() in name.lower():
            print(f"使用麥克風 {idx}：{name}")
            return idx

    try:
        default_idx = sd.default.device[0]
        if default_idx is not None and default_idx >= 0:
            print(f"使用預設麥克風 {default_idx}")
            return default_idx
    except Exception:
        pass

    print(f"使用第一個麥克風 {mics[0][0]}：{mics[0][1]}")
    return mics[0][0]


def set_microphone(index):
    """手動指定要使用的麥克風編號"""
    global _mic_index
    _mic_index = index


def get_microphone():
    """取得目前使用的麥克風編號（未設定則自動偵測）"""
    global _mic_index
    if _mic_index is None:
        _mic_index = find_microphone()
    return _mic_index


# ========== 模型載入 ==========
def load_voice_models():
    """載入 Vosk 與聲紋模型（啟動時呼叫一次）"""
    global _vosk_model, _encoder
    if _vosk_model is None:
        _vosk_model = vosk.Model(VOSK_MODEL)
    if _encoder is None:
        _encoder = VoiceEncoder()
    return True


def load_voiceprint(person_id):
    """載入某個人的註冊聲紋，回傳向量或 None"""
    path = os.path.join(DATA_DIR, person_id, "voiceprint.npy")
    if os.path.exists(path):
        return np.load(path)
    return None


# ========== 錄音與驗證 ==========
def record_audio(seconds=RECORD_SECONDS):
    """錄音，回傳 float32 波形"""
    mic = get_microphone()
    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                   channels=1, dtype='float32', device=mic)
    sd.wait()
    return audio.flatten()


def _normalize(text):
    return "".join(S2T.get(ch, ch) for ch in text.replace(" ", ""))


def _cosine(a, b):
    return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))


def check_passphrase(audio):
    """驗暗號，回傳 (是否通過, 辨識文字)"""
    int16 = (audio * 32767).astype(np.int16).tobytes()
    rec = vosk.KaldiRecognizer(_vosk_model, SAMPLE_RATE, GRAMMAR)
    rec.AcceptWaveform(int16)
    result = json.loads(rec.FinalResult())
    raw = result.get("text", "").replace(" ", "")
    norm = _normalize(raw)
    target = _normalize(PASSWORD)
    passed = (norm == target) or (target in norm) or (norm and norm in target)
    return passed, norm


def check_voiceprint(audio, voiceprint):
    """驗聲紋，回傳 (是否通過, 相似度)"""
    tmp = "_temp_voice.wav"
    sf.write(tmp, audio, SAMPLE_RATE)
    try:
        wav = preprocess_wav(tmp)
        embed = _encoder.embed_utterance(wav)
        sim = _cosine(voiceprint, embed)
        return sim >= VOICE_THRESHOLD, float(sim)
    except Exception:
        return False, 0.0
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def verify_once(audio, voiceprint):
    """
    驗證一段錄音，同時驗暗號+聲紋。
    回傳 dict：{passed, phrase_ok, voice_ok, text, similarity, reason}
    """
    pass_phrase, text = check_passphrase(audio)
    pass_voice, sim = check_voiceprint(audio, voiceprint)
    passed = pass_phrase and pass_voice

    if passed:
        reason = ""
    elif not pass_phrase and not pass_voice:
        reason = "暗號和聲紋都不符"
    elif not pass_phrase:
        reason = "暗號不符"
    else:
        reason = "聲紋不符（聲音不像本人）"

    return {
        "passed": passed,
        "phrase_ok": pass_phrase,
        "voice_ok": pass_voice,
        "text": text,
        "similarity": sim,
        "reason": reason,
    }


# ========== 單獨測試 ==========
if __name__ == "__main__":
    print("可用麥克風：")
    for idx, name in list_microphones():
        print(f"  {idx}: {name}")
    print()

    print("載入模型中...")
    load_voice_models()
    person = "person_03"
    vp = load_voiceprint(person)
    if vp is None:
        print(f"找不到 {person} 的聲紋")
        exit()
    print(f"已載入 {person} 聲紋\n")

    MAX_RETRY = 3
    for attempt in range(1, MAX_RETRY + 1):
        input(f"[第 {attempt}/{MAX_RETRY} 次] 按 Enter 錄音...")
        print("● 錄音中，請說出暗號...")
        audio = record_audio()
        r = verify_once(audio, vp)
        print(f"  暗號：{'✓' if r['phrase_ok'] else '✗'}（聽到「{r['text']}」）")
        print(f"  聲紋：{'✓' if r['voice_ok'] else '✗'}（相似度 {r['similarity']:.3f}）")
        if r["passed"]:
            print("  ✅ 聲音關通過！\n")
            break
        else:
            print(f"  ✗ {r['reason']}")
            if attempt < MAX_RETRY:
                print("  請再試一次\n")
    else:
        print("\n❌ 聲音關失敗")