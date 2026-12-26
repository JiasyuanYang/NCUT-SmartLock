"""
階段二：聲紋驗證（陽春版）
現場錄音 → 算聲紋 → 跟註冊聲紋比相似度
"""
import sounddevice as sd
import numpy as np
import os
from resemblyzer import VoiceEncoder, preprocess_wav
import soundfile as sf

MIC_INDEX = 1
SAMPLE_RATE = 16000
RECORD_SECONDS = 4
DATA_DIR = "data"
PERSON_ID = "person_03"     # 要驗證對比的對象
THRESHOLD = 0.75            # 初始門檻（之後校準）

print("載入聲紋模型中...")
encoder = VoiceEncoder()
print("完成\n")

# 載入註冊聲紋
vp_path = os.path.join(DATA_DIR, PERSON_ID, "voiceprint.npy")
if not os.path.exists(vp_path):
    print(f"找不到 {PERSON_ID} 的聲紋，請先跑 enroll_voice.py")
    exit()
voiceprint = np.load(vp_path)
print(f"已載入 {PERSON_ID} 的註冊聲紋\n")

def record(seconds):
    print(f"● 錄音中（{seconds}秒），請說話...")
    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                   channels=1, dtype='float32', device=MIC_INDEX)
    sd.wait()
    print("  錄音結束")
    return audio.flatten()

def cosine_similarity(a, b):
    return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))

print("=" * 45)
print(f"對比對象：{PERSON_ID}  |  門檻：{THRESHOLD}")
print("按 Enter 錄音測試，q 離開")
print("=" * 45)

while True:
    cmd = input("\n按 Enter 錄音（q 離開）：")
    if cmd.lower() == 'q':
        break

    audio = record(RECORD_SECONDS)
    # 暫存成檔案再處理（Resemblyzer 需要）
    sf.write("_temp.wav", audio, SAMPLE_RATE)
    try:
        wav = preprocess_wav("_temp.wav")
        test_embed = encoder.embed_utterance(wav)
    except Exception as e:
        print(f"處理失敗（可能太短或太安靜）：{e}")
        continue

    sim = cosine_similarity(voiceprint, test_embed)
    print(f"聲紋相似度：{sim:.3f}")

    if sim >= THRESHOLD:
        print(f"✅ 是 {PERSON_ID} 本人（相似度 {sim:.3f} ≥ {THRESHOLD}）")
    else:
        print(f"❌ 不是本人（相似度 {sim:.3f} < {THRESHOLD}）")

# 清理暫存
if os.path.exists("_temp.wav"):
    os.remove("_temp.wav")
print("\n結束")