"""
聲音關（合併版）：一段錄音同時驗暗號 + 聲紋
Cascade 架構中的最後一關，暗號✓且聲紋✓才通過，失敗可重試
"""
import vosk
import sounddevice as sd
import numpy as np
import json
import queue
import time as t
import os
from resemblyzer import VoiceEncoder, preprocess_wav
import soundfile as sf

# ========== 設定 ==========
VOSK_MODEL = "vosk-model-small-cn-0.22"
MIC_INDEX = 1
SAMPLE_RATE = 16000
RECORD_SECONDS = 4
DATA_DIR = "data"
PERSON_ID = "person_03"

PASSWORD = "REPLACE_VOICE_PHRASE"
VOICE_THRESHOLD = 0.75      # 聲紋門檻
MAX_RETRY = 3               # 失敗重試次數

S2T = {"开": "開", "门": "門", "芝": "芝", "麻": "麻",
       "请": "請", "进": "進", "你": "你", "好": "好"}
GRAMMAR = json.dumps(["开 门", "[unk]"], ensure_ascii=False)

# ========== 載入模型 ==========
print("載入模型中（Vosk + 聲紋）...")
vosk_model = vosk.Model(VOSK_MODEL)
encoder = VoiceEncoder()
voiceprint = np.load(os.path.join(DATA_DIR, PERSON_ID, "voiceprint.npy"))
print("模型載入完成\n")

# ========== 工具函式 ==========
def normalize(text):
    return "".join(S2T.get(ch, ch) for ch in text.replace(" ", ""))

def cosine(a, b):
    return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))

def record_audio(seconds):
    """錄音，回傳 float32 波形"""
    print(f"● 錄音中（{seconds}秒），請說出暗號...")
    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                   channels=1, dtype='float32', device=MIC_INDEX)
    sd.wait()
    return audio.flatten()

def check_passphrase(audio):
    """用 Vosk 驗暗號，回傳 (是否通過, 辨識文字)"""
    # Vosk 需要 int16 bytes
    int16 = (audio * 32767).astype(np.int16).tobytes()
    rec = vosk.KaldiRecognizer(vosk_model, SAMPLE_RATE, GRAMMAR)
    rec.AcceptWaveform(int16)
    result = json.loads(rec.FinalResult())
    raw = result.get("text", "").replace(" ", "")
    norm = normalize(raw)
    target = normalize(PASSWORD)
    passed = (norm == target) or (target in norm) or (norm and norm in target)
    return passed, norm

def check_voiceprint(audio):
    """用 Resemblyzer 驗聲紋，回傳 (是否通過, 相似度)"""
    sf.write("_temp.wav", audio, SAMPLE_RATE)
    try:
        wav = preprocess_wav("_temp.wav")
        embed = encoder.embed_utterance(wav)
        sim = cosine(voiceprint, embed)
        return sim >= VOICE_THRESHOLD, sim
    except Exception as e:
        print(f"  聲紋處理失敗：{e}")
        return False, 0.0
    finally:
        if os.path.exists("_temp.wav"):
            os.remove("_temp.wav")

def voice_gate():
    """聲音關主邏輯，回傳 True/False"""
    for attempt in range(1, MAX_RETRY + 1):
        print(f"\n--- 第 {attempt}/{MAX_RETRY} 次嘗試 ---")
        input("按 Enter 開始錄音...")
        audio = record_audio(RECORD_SECONDS)

        # 同一段錄音，兩種驗證
        pass_phrase, text = check_passphrase(audio)
        pass_voice, sim = check_voiceprint(audio)

        print(f"  暗號：{'✓' if pass_phrase else '✗'}（聽到「{text}」）")
        print(f"  聲紋：{'✓' if pass_voice else '✗'}（相似度 {sim:.3f}）")

        if pass_phrase and pass_voice:
            print("  ✅ 聲音關通過！")
            return True
        else:
            # 明確告訴使用者哪裡沒過
            if not pass_phrase and not pass_voice:
                print("  ✗ 暗號和聲紋都不符")
            elif not pass_phrase:
                print("  ✗ 暗號不符（請說出正確暗號）")
            else:
                print("  ✗ 聲紋不符（聲音不像本人）")
            if attempt < MAX_RETRY:
                print("  請再試一次...")

    print("\n❌ 聲音關失敗（已達重試上限）")
    return False

# ========== 執行 ==========
print("=" * 45)
print(f"  聲音關驗證  |  對象：{PERSON_ID}")
print(f"  暗號：「{PASSWORD}」  |  聲紋門檻：{VOICE_THRESHOLD}")
print("=" * 45)

result = voice_gate()

print("\n" + "=" * 45)
if result:
    print("  🔓 驗證成功（模擬開鎖）")
else:
    print("  🔒 驗證失敗，保持上鎖")
print("=" * 45)