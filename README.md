# SmartLock 智慧安全鎖
[專題展示](https://ncut-smartlock-exhibit.jiasyuan-y.chatgpt.site)

Project 5.0 對應 Windows v1.0.3 TkFix 候選封裝。此版供程式審閱，請勿直接燒錄使用。

## 閱讀順序
1. 從 main_app.py 查看介面與驗證流程。
2. 在 modules 閱讀 face_module、voice_module、finger_module 的辨識流程，以及註冊與使用者管理。
3. 對照 lock_module、wifi_module 與 smartlock_esp32/smartlock_esp32.ino 查看電腦和控制板的通訊。telegram_module 處理通知。

## 重建條件
使用 Windows、Python 3.11 與獨立環境。environment.txt 為封裝環境快照，未經乾淨環境驗證。resemblyzer 0.1.4 的 typing 相依性檢查未通過。
另備 ESP32 Arduino 核心、ESP32Servo、Adafruit Fingerprint Sensor Library。先核對接線，再於私人副本設定所有 REPLACE_ 標記，兩端權杖及基地台資料須一致。請勿提交實際設定。
補齊下列資源後由專案根目錄執行 python main_app.py，重新註冊測試者。未附個資、樣本、模型權重與安裝程式。尚未驗證韌體編譯及實機開鎖。

- blaze_face_short_range.tflite
- face_landmarker.task
- vosk-model-small-cn-0.22
- assets/ncut_logo.png
- models/spkrec-ecapa-voxceleb/classifier.ckpt
- models/spkrec-ecapa-voxceleb/embedding_model.ckpt
- models/spkrec-ecapa-voxceleb/hyperparams.yaml
- models/spkrec-ecapa-voxceleb/label_encoder.ckpt
- models/spkrec-ecapa-voxceleb/mean_var_norm_emb.ckpt
## 展示與原始碼

| 專題展示網站 | GitHub 原始碼 |
|:---:|:---:|
| [<img src="site.png" width="200" alt="開啟專題網站">](https://ncut-smartlock-exhibit.jiasyuan-y.chatgpt.site) | [<img src="github.png" width="200" alt="查看原始碼">](https://github.com/JiasyuanYang/NCUT-SmartLock) |
