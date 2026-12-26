"""
階段一 v3：Vosk 固定暗號辨識（關鍵字命中 + 簡繁相容）
暗號採寬鬆匹配，精確身份驗證交給聲紋
"""
import vosk
import sounddevice as sd
import json
import queue
import time as t

MODEL_PATH = "vosk-model-small-cn-0.22"
MIC_INDEX = 1
SAMPLE_RATE = 16000
RECORD_SECONDS = 4
PASSWORD = "REPLACE_VOICE_PHRASE"

S2T = {"开": "開", "门": "門", "芝": "芝", "麻": "麻",
       "请": "請", "进": "進", "你": "你", "好": "好"}

def normalize(text):
    return "".join(S2T.get(ch, ch) for ch in text.replace(" ", ""))

grammar = json.dumps(["开 门", "[unk]"], ensure_ascii=False)

print("載入 Vosk 模型中...")
model = vosk.Model(MODEL_PATH)
print("模型載入完成\n")

def record_and_recognize():
    q = queue.Queue()
    def callback(indata, frames, time_info, status):
        q.put(bytes(indata))

    rec = vosk.KaldiRecognizer(model, SAMPLE_RATE, grammar)
    result_text = ""
    print(f"● 錄音中（{RECORD_SECONDS}秒），請說話...")
    with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=8000,
                           device=MIC_INDEX, dtype='int16',
                           channels=1, callback=callback):
        start = t.time()
        while t.time() - start < RECORD_SECONDS:
            data = q.get()
            if rec.AcceptWaveform(data):
                res = json.loads(rec.Result())
                result_text += res.get("text", "")
    final = json.loads(rec.FinalResult())
    result_text += final.get("text", "")
    return result_text.replace(" ", "")

def check_password(raw):
    """關鍵字命中判斷，回傳 (是否通過, 標準化文字)"""
    norm = normalize(raw)
    target = normalize(PASSWORD)
    if norm == target:
        return True, norm
    if target in norm or (norm and norm in target):
        return True, norm
    return False, norm

print("=" * 40)
print(f"暗號：「{PASSWORD}」")
print("按 Enter 錄音，q 離開")
print("=" * 40)

while True:
    cmd = input("\n按 Enter 錄音（q 離開）：")
    if cmd.lower() == 'q':
        break
    raw = record_and_recognize()
    ok, norm = check_password(raw)
    print(f"辨識結果：「{raw}」（標準化：「{norm}」）")
    if ok:
        print("✅ 暗號通過（精確身份由聲紋把關）")
    else:
        print("❌ 沒聽到暗號，不通過")

print("\n結束")