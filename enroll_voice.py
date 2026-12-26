"""
聲紋註冊：錄多句話，算平均聲紋向量存檔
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
TARGET = 10          # 建議錄幾段

print("載入聲紋模型中...")
encoder = VoiceEncoder()
print("完成\n")

person_id = input("請輸入編號（例如 person_03）：").strip()
voices_dir = os.path.join(DATA_DIR, person_id, "voices")
os.makedirs(voices_dir, exist_ok=True)

existing = [f for f in os.listdir(voices_dir) if f.endswith(".wav")]
count = len(existing)
print(f"{person_id} 目前已有 {count} 段錄音，接續編號。\n")

def record(seconds):
    print(f"● 錄音中（{seconds}秒），請說話...")
    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                   channels=1, dtype='float32', device=MIC_INDEX)
    sd.wait()
    print("  錄音結束")
    return audio.flatten()

print(f"【說明】建議錄 {TARGET} 段，每段唸一句話")
print("可都唸「開門」，或唸不同句子（不同句子聲紋更穩健）")
print("每段按 Enter 開始錄，輸入 q 提前結束\n")

while True:
    remain = max(TARGET - count, 0)
    cmd = input(f"已錄 {count} 段，還建議 {remain} 段。按 Enter 錄音（q 結束）：")
    if cmd.lower() == 'q':
        break
    audio = record(RECORD_SECONDS)
    count += 1
    path = os.path.join(voices_dir, f"v_{count:02d}.wav")
    sf.write(path, audio, SAMPLE_RATE)
    print(f"  已存 v_{count:02d}.wav\n")

# 檢查有沒有足夠錄音
wav_files = [f for f in os.listdir(voices_dir) if f.endswith(".wav")]
if len(wav_files) == 0:
    print("沒有任何錄音，結束。")
    exit()

# 用所有錄音算平均聲紋向量
print("\n計算聲紋向量中...")
embeds = []
for f in wav_files:
    try:
        wav = preprocess_wav(os.path.join(voices_dir, f))
        embeds.append(encoder.embed_utterance(wav))
    except Exception as e:
        print(f"  [跳過] {f}：{e}")

if not embeds:
    print("所有錄音都無法處理，請重錄。")
    exit()

voiceprint = np.mean(embeds, axis=0)
np.save(os.path.join(DATA_DIR, person_id, "voiceprint.npy"), voiceprint)
print(f"\n聲紋已存檔：{person_id}/voiceprint.npy（用了 {len(embeds)} 段）")
print(f"{person_id} 聲紋註冊完成！")