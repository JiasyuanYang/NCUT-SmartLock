# 安裝公開版或重建研究環境

## Windows x64 公開版

1. 從 [GitHub Releases](https://github.com/JiasyuanYang/NCUT-SmartLock/releases/tag/v1.0.4-public) 下載 `SmartLock_Setup_1_0_4_public.exe`。檔案大小為 555,182,264 位元組。可在下載目錄用 PowerShell 執行以下指令，比對結果後再安裝。

   ```powershell
   Get-FileHash .\SmartLock_Setup_1_0_4_public.exe -Algorithm SHA256
   ```

   SHA-256 為 `ee3fda9f654ecd85f47cd0f887aa14c5cbf17d4ef844bdd267fc851330e30a68`。

2. 安裝前備份既有使用者資料。安裝程式會檢查 Visual C++ x64 執行環境。從開始選單開啟 SmartLock Public。
3. 僅供非商業研究使用。依 [InsightFace 模型說明](https://github.com/deepinsight/insightface/tree/master/model_zoo) 自行取得並解壓 buffalo_l。首次啟動選擇直接包含下列兩個檔案的資料夾，程式核對 SHA-256 後匯入。

   | 檔案 | 預期 SHA-256 |
   |---|---|
   | det_10g.onnx | `5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91` |
   | w600k_r50.onnx | `4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43` |

4. 每次啟動請輸入自有 ESP32 的 API Token 和門鎖熱點密碼。Windows 自動連線會儲存 Wi-Fi 設定。若無相容門鎖及配對資料，無法完成實機驗證。
5. 若使用 Telegram，電腦連線至門鎖時也須能存取網際網路。設定機器人權杖、啟用 OTP 並綁定使用者，再依[操作說明](https://jiasyuanyang.github.io/NCUT-SmartLock/#operation)測試。

## 從 main 原始碼重建

本分支為 Project 5.1 去識別化審閱版，使用原始碼內的配對占位符。下列程序用於執行研究程式，不含完整 Public 安裝包的啟動介面與封裝工具。

### 環境與硬體

- Windows、Python 3.11、獨立虛擬環境。對照 [environment.txt](../environment.txt) 核對套件。這是封裝環境快照，尚未驗證乾淨環境重建。原環境的 pip check 回報 resemblyzer 0.1.4 缺少 typing，需確認相容性並重新測試。
- 攝影機、麥克風、ESP32、AS608、伺服馬達及鎖具。依 [韌體](../smartlock_esp32/smartlock_esp32.ino) 核對實際接線、控制板及供電。
- Arduino ESP32 核心、ESP32Servo、Adafruit Fingerprint Sensor Library。

### 專案根目錄下的資源

| 用途 | 相對路徑 |
|---|---|
| SCRFD 人臉定位 | `models/det_10g.onnx` |
| ArcFace 特徵 | `models/w600k_r50.onnx` |
| MediaPipe 相關工具 | `blaze_face_short_range.tflite`、`face_landmarker.task` |
| 中文語音辨識 | `vosk-model-small-cn-0.22/` 完整目錄 |
| 聲紋模型 | `models/spkrec-ecapa-voxceleb/` 下的 classifier.ckpt、embedding_model.ckpt、hyperparams.yaml、label_encoder.ckpt、mean_var_norm_emb.ckpt |
| 介面圖檔 | `assets/ncut_logo.png` |

參考 [download_models.py](../download_models.py) 核對模型來源，按各資源授權另行取得。公開副本未附上述資源。

### 啟動前

1. 在私人工作副本逐一檢查 REPLACE_ 標記。配對兩端 API 權杖及基地台設定，另設測試暗號。電腦端 LOCK_PASS 對應韌體 AP_PASS，兩端 API_TOKEN 必須一致。WIFI_SSID、WIFI_PASS 供 ESP32 連接外部網路。不要提交實際密碼、權杖、註冊樣本或聊天識別碼。
2. 在隔離測試環境確認套件及模型，以自有設定編譯並燒錄 ESP32。確認韌體版本與實體門閂動作，單獨安裝 Windows 程式不會變更回鎖時間。
3. 從根目錄執行 `python main_app.py`，註冊經同意的測試者，依[測試清單](verification.md)分別記錄介面與機構結果。
