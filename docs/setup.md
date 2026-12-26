# 重建條件與資源清單

本頁供程式審閱與實驗室重建參考。公開副本不能直接燒錄部署。

## 環境與硬體

- Windows、Python 3.11、獨立虛擬環境。對照 [environment.txt](../environment.txt) 核對套件。這是封裝環境快照，尚未驗證乾淨環境重建。原環境的 pip check 回報 resemblyzer 0.1.4 缺少 typing，需確認相容性並重新測試。
- 攝影機、麥克風、ESP32、AS608、伺服馬達及鎖具。依 [韌體](../smartlock_esp32/smartlock_esp32.ino) 核對實際接線、控制板及供電。
- Arduino ESP32 核心、ESP32Servo、Adafruit Fingerprint Sensor Library。

## 專案根目錄下的資源

| 用途 | 相對路徑 |
|---|---|
| SCRFD 人臉定位 | `models/det_10g.onnx` |
| ArcFace 特徵 | `models/w600k_r50.onnx` |
| MediaPipe 相關工具 | `blaze_face_short_range.tflite`、`face_landmarker.task` |
| 中文語音辨識 | `vosk-model-small-cn-0.22/` 完整目錄 |
| 聲紋模型 | `models/spkrec-ecapa-voxceleb/` 下的 classifier.ckpt、embedding_model.ckpt、hyperparams.yaml、label_encoder.ckpt、mean_var_norm_emb.ckpt |
| 介面圖檔 | `assets/ncut_logo.png` |

參考 [download_models.py](../download_models.py) 核對模型來源，按各資源授權另行取得。公開副本未附上述資源。

## 啟動前

1. 在私人工作副本逐一檢查 REPLACE_ 標記。配對兩端 API 權杖及基地台設定，另設測試暗號。不要提交實際密碼、權杖、註冊樣本或聊天識別碼。
2. 在隔離測試環境確認套件、模型與韌體編譯結果，再從根目錄執行 `python main_app.py`。
3. 重新註冊經同意的測試者，依[測試清單](verification.md)分別記錄介面與機構結果。
