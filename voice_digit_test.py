"""
驗證碼數字辨識測試：用 logs/voice_fail 裡失敗的錄音，比較三種辨識方式哪一種聽得對
執行：python voice_digit_test.py   （結果也會存到 logs/digit_test.txt）
"""
import glob
import os
import soundfile as sf
import numpy as np
from modules import voice_module as vm

vm.load_voice_models()
lines = []
files = sorted(glob.glob(os.path.join("logs", "voice_fail", "*.wav")))
score = {name: 0 for name, _ in vm.CODE_STRATEGIES}
score["任一方式"] = 0
n = 0
for f in files:
    code = os.path.splitext(os.path.basename(f))[0].split("_")[-1]
    if not code.isdigit():
        continue
    audio, sr = sf.read(f, dtype="float32")
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
    n += 1
    row, ok_any = [f"{os.path.basename(f)}  正確 {code}"], False
    for name, grammar in vm.CODE_STRATEGIES:
        heard = [vm._digits_of(t) for t in vm._recognize(pcm, grammar)]
        ok = any(code in d for d in heard)
        ok_any |= ok
        score[name] += ok
        row.append(f"   {'✓' if ok else '✗'} {name:6}：{' / '.join(heard[:3])}")
    score["任一方式"] += ok_any
    lines += row
lines.append("")
lines.append(f"共 {n} 段失敗錄音，各方式聽對幾段：")
for k, v in score.items():
    lines.append(f"  {k}：{v} / {n}")
text = "\n".join(lines)
print(text)
os.makedirs("logs", exist_ok=True)
with open(os.path.join("logs", "digit_test.txt"), "w", encoding="utf-8") as fp:
    fp.write(text)
