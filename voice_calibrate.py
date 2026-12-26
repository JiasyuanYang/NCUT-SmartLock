"""
聲紋校準工具：用實測數據決定「門檻、要不要降噪、比對方式」

用法（在專案資料夾執行）：python voice_calibrate.py
  1. 錄本人測試樣本：照提示唸驗證句，建議 15 次以上，換幾個位置／環境（安靜、開電扇、有人講話）
  2. 錄冒充者樣本：請同學唸同一句，或用手機播 YouTube 人聲給麥克風錄
     也可以直接把 wav 檔放進 data/voice_test/impostor/（長檔案會自動切成 4 秒片段）
  3. 分析：比較 2 種聲紋模型（ECAPA / Resemblyzer）× 3 種處理方式，畫圖並建議設定，
     可直接寫入 config.json（這張圖可以當報告裡「模型比較」的實驗結果）

測試樣本放在 data/voice_test/，不會被加入使用者的聲紋樣本。
"""
import os
import time
import numpy as np
import soundfile as sf

from modules import voice_module, user_module, config_module

TEST_DIR = os.path.join("data", "voice_test")
IMP_DIR = os.path.join(TEST_DIR, "impostor")
SEG_SEC = 4
MAX_SEG_PER_FILE = 20
METHODS = [("mean", False), ("topk", False), ("topk", True)]
MODE_NAME = {"mean": "平均聲紋", "topk": f"逐句前{voice_module.TOP_K}名"}
ENGINE_NAME = {"ecapa": "ECAPA", "resemblyzer": "Resemblyzer"}


def _label(r):
    return (f"{ENGINE_NAME[r['engine']]}｜{MODE_NAME[r['mode']]}"
            f"｜降噪{'開' if r['denoise'] else '關'}")


# ========== 錄音 ==========
def _record_series(out_dir, prefix, count, need_quality):
    os.makedirs(out_dir, exist_ok=True)
    have = len([f for f in os.listdir(out_dir) if f.startswith(prefix)])
    print(f"\n目前已有 {have} 筆。每次按 Enter 開始錄 {voice_module.RECORD_SECONDS} 秒，輸入 q 結束。")
    n = 0
    while n < count:
        cmd = input(f"[{n + 1}/{count}] 請唸「{voice_module.VERIFY_PHRASE}」，按 Enter 開始：")
        if cmd.strip().lower() == "q":
            break
        audio = voice_module.record_audio()
        info = voice_module.analyze_quality(audio)
        problem = voice_module.quality_problem(info)
        if problem and (need_quality or info["speech_sec"] < 0.3):
            print(f"  ✗ {problem}（說話 {info['speech_sec']:.1f}s，SNR {info['snr_db']:.0f}dB），這筆不算")
            continue
        path = os.path.join(out_dir, f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.wav")
        sf.write(path, audio, voice_module.SAMPLE_RATE)
        print(f"  ✓ 已存（說話 {info['speech_sec']:.1f}s，SNR {info['snr_db']:.0f}dB）")
        n += 1


def _choose_user():
    users = user_module.list_users()
    if not users:
        print("沒有使用者")
        return None
    for i, (pid, name) in enumerate(users, 1):
        print(f"  {i}. {name}（{pid}）")
    s = input("選擇使用者編號：").strip()
    try:
        return users[int(s) - 1][0]
    except Exception:
        print("輸入錯誤")
        return None


# ========== 讀取測試檔 ==========
def _load_segments(path):
    """讀檔；長檔案切成 SEG_SEC 秒、有說話的片段"""
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if sr != voice_module.SAMPLE_RATE:
        import librosa
        audio = librosa.resample(audio, orig_sr=sr, target_sr=voice_module.SAMPLE_RATE)
    seg = SEG_SEC * voice_module.SAMPLE_RATE
    if len(audio) <= seg * 1.5:
        return [audio]
    out = []
    for s in range(0, len(audio) - seg + 1, seg):
        chunk = audio[s:s + seg]
        if voice_module.analyze_quality(chunk)["speech_sec"] >= voice_module.MIN_SPEECH_SEC:
            out.append(chunk)
        if len(out) >= MAX_SEG_PER_FILE:
            break
    return out


def _load_dir(d, prefix=""):
    clips = []
    if not os.path.isdir(d):
        return clips
    for f in sorted(os.listdir(d)):
        if f.startswith(prefix) and f.lower().endswith((".wav", ".flac", ".ogg", ".mp3")):
            try:
                clips += _load_segments(os.path.join(d, f))
            except Exception as e:
                print(f"  [略過] {f}：{e}")
    return clips


def _embed_all(clips, denoise, engine):
    out = []
    for c in clips:
        try:
            out.append(voice_module.embed_audio(c, denoise=denoise, engine=engine))
        except Exception:
            pass
    return np.array(out)


# ========== 分析 ==========
def _rates(selfs, imps, t):
    frr = float(np.mean(selfs < t))
    far = float(np.mean(imps >= t))
    return frr, far


def _pick_threshold(selfs, imps):
    """分得開：取中間；分不開：取等錯誤率（EER）點"""
    if selfs.min() > imps.max():
        t = (selfs.min() + imps.max()) / 2
        return t, 0.0, selfs.min() - imps.max()
    grid = np.arange(0.40, 0.98, 0.0025)
    best_t, best_gap, eer = grid[0], 9, 1
    for t in grid:
        frr, far = _rates(selfs, imps, t)
        if abs(frr - far) < best_gap:
            best_t, best_gap, eer = t, abs(frr - far), (frr + far) / 2
    return float(best_t), float(eer), float(selfs.min() - imps.max())


def analyze(pid):
    self_clips = _load_dir(os.path.join(TEST_DIR, pid), "self_")
    imp_clips = _load_dir(IMP_DIR)
    print(f"\n本人測試 {len(self_clips)} 筆，冒充者 {len(imp_clips)} 筆")
    if len(self_clips) < 5 or len(imp_clips) < 5:
        print("兩邊都至少要 5 筆才能分析，請先錄音")
        return

    cur = voice_module.load_settings()
    engines = voice_module.available_engines()
    print("可用的聲紋模型：", ", ".join(ENGINE_NAME[e] for e in engines))
    results = []
    for engine in engines:
        for mode, dn in METHODS:
            print(f"計算中：{ENGINE_NAME[engine]}｜{MODE_NAME[mode]}｜降噪{'開' if dn else '關'}…")
            _, samples = voice_module.sample_embeddings(pid, denoise=dn, engine=engine)
            if len(samples) == 0:
                print("這位使用者沒有聲紋錄音檔")
                return
            mean = samples.mean(axis=0)
            vp = {"mean": mean / np.linalg.norm(mean), "samples": samples}
            se = _embed_all(self_clips, dn, engine)
            ie = _embed_all(imp_clips, dn, engine)
            selfs = np.array([voice_module.score(e, vp, mode) for e in se])
            imps = np.array([voice_module.score(e, vp, mode) for e in ie])
            t, eer, margin = _pick_threshold(selfs, imps)
            frr, far = _rates(selfs, imps, t)
            results.append(dict(engine=engine, mode=mode, denoise=dn, selfs=selfs, imps=imps,
                                t=t, eer=eer, margin=margin, frr=frr, far=far))

    print("\n" + "=" * 92)
    print(f"{'組合':<30}{'本人 最低/平均':<16}{'冒充 最高/平均':<16}{'間距':>7}{'EER':>7}{'建議門檻':>9}")
    print("-" * 92)
    for r in results:
        print(f"{_label(r):<28}{r['selfs'].min():.3f}/{r['selfs'].mean():.3f}     "
              f"{r['imps'].max():.3f}/{r['imps'].mean():.3f}     "
              f"{r['margin']:+.3f}{r['eer'] * 100:6.1f}%{r['t']:9.3f}")
    print("=" * 92)
    print("間距 = 本人最低分 − 冒充最高分，正數代表完全分得開，越大越好")
    print("注意：兩個模型的分數尺度不同，請比較「間距」和「EER」，不要直接比分數")

    # 目前設定的表現
    now = [r for r in results if r["engine"] == cur["engine"] and r["mode"] == cur["mode"]
           and r["denoise"] == cur["denoise"]]
    if now:
        frr, far = _rates(now[0]["selfs"], now[0]["imps"], cur["threshold"])
        print(f"\n目前設定（{_label(now[0])}，門檻 {cur['threshold']:.2f}）："
              f"本人被拒 {frr * 100:.0f}%，冒充者通過 {far * 100:.0f}%")

    best = sorted(results, key=lambda r: (r["eer"], -r["margin"]))[0]
    print(f"\n★ 建議：{_label(best)}，門檻 {best['t']:.3f}")
    print(f"   在這批測試中：本人被拒 {best['frr'] * 100:.0f}%，冒充者通過 {best['far'] * 100:.0f}%")

    _plot(results, best, pid)

    if input("\n要把建議設定寫入 config.json 嗎？(y/n)：").strip().lower() == "y":
        cfg = config_module.load_config()
        th = dict(cfg.get("voice_thresholds", {}))
        th[best["engine"]] = round(best["t"], 3)
        cfg.update(voice_engine=best["engine"], voice_thresholds=th,
                   voice_denoise=best["denoise"], voice_mode=best["mode"])
        cfg.pop("voice_threshold", None)
        config_module.save_config(cfg)
        print("已寫入，重新開啟 main_app.py 後生效")


def _plot(results, best, pid):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        plt.rcParams["font.sans-serif"] = ["Microsoft JhengHei", "Noto Sans CJK TC", "DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False
        engines = list(dict.fromkeys(r["engine"] for r in results))
        fig, axes = plt.subplots(len(engines), len(METHODS), figsize=(15, 4.2 * len(engines)),
                                 squeeze=False)
        for ax, r in zip(axes.flat, results):
            allv = np.concatenate([r["selfs"], r["imps"]])
            bins = np.linspace(min(0.0, allv.min()), 1.0, 41)
            ax.hist(r["imps"], bins=bins, alpha=0.6, color="#ef4444", label=f"冒充者 ({len(r['imps'])})")
            ax.hist(r["selfs"], bins=bins, alpha=0.6, color="#22c55e", label=f"本人 ({len(r['selfs'])})")
            ax.axvline(r["t"], color="black", linestyle="--", label=f"建議門檻 {r['t']:.3f}")
            star = " ★" if r is best else ""
            ax.set_title(f"{_label(r)}\nEER {r['eer'] * 100:.1f}%　間距 {r['margin']:+.3f}{star}",
                         fontsize=10)
            ax.legend(fontsize=9)
            ax.set_ylabel("次數")
        for ax in axes[-1]:
            ax.set_xlabel("聲紋分數")
        fig.suptitle(f"聲紋校準（{user_module.get_display_name(pid)}）")
        fig.tight_layout()
        fig.savefig("voice_calibration.png", dpi=120)
        print("圖已存成 voice_calibration.png（可以放進報告）")
    except Exception as e:
        print(f"畫圖失敗：{e}")


# ========== 主選單 ==========
def main():
    print("=" * 50)
    print("  聲紋校準工具")
    print("=" * 50)
    print("麥克風：", dict(voice_module.list_microphones()).get(voice_module.get_microphone()))
    cfg = config_module.load_config()
    if cfg.get("mic_index") is not None or cfg.get("mic_name"):
        voice_module.set_microphone(cfg.get("mic_index"), cfg.get("mic_name"))
    pid = _choose_user()
    if not pid:
        return
    while True:
        print(f"\n使用者：{user_module.get_display_name(pid)}（{pid}）")
        print("  1. 錄本人測試樣本")
        print("  2. 錄冒充者樣本（同學唸、或手機播 YouTube 人聲）")
        print("  3. 分析並建議門檻")
        print("  4. 換使用者")
        print("  0. 離開")
        c = input("選擇：").strip()
        if c == "1":
            _record_series(os.path.join(TEST_DIR, pid), "self_", 15, need_quality=True)
        elif c == "2":
            _record_series(IMP_DIR, "imp_", 15, need_quality=False)
        elif c == "3":
            analyze(pid)
        elif c == "4":
            pid = _choose_user() or pid
        elif c == "0":
            break


if __name__ == "__main__":
    main()
