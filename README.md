# SmartLock 智慧安全鎖

國立勤益科技大學 · 電子工程系實務專題

當指紋辨識出一位使用者，鏡頭前的人和說出暗號的人是否也符合這個身分？SmartLock 依序核對指紋、人臉與聲紋，由 Windows 電腦整合結果，再透過 Wi-Fi 通知 ESP32 控制門鎖。

[專題展示網站](https://jiasyuanyang.github.io/NCUT-SmartLock/) · [五代開發紀錄](CHANGELOG.md) · [重建與模型清單](docs/setup.md) · [測試範圍](docs/verification.md)

## 版本與下載

| 項目 | 用途與範圍 |
|---|---|
| [Project 5.1 原始碼](main_app.py) | 對應團隊 V5 的修訂版。已移除實際裝置憑證，需自行設定與準備模型。 |
| Windows v1.0.4 Stable | 團隊實機展示版，採限制存取，不對外提供內含裝置設定的安裝檔。 |
| [Windows v1.0.4 Public](https://github.com/JiasyuanYang/NCUT-SmartLock/releases/tag/v1.0.4-public) | 公開研究版。首次匯入人臉模型，每次啟動輸入自有裝置的配對資料。 |

要安裝公開版，請選擇發行頁的 **SmartLock_Setup_1_0_4_public.exe**。該頁自動產生的 Source code 壓縮檔對應發行當時的舊快照。最新審閱版請看 main 分支。公開版特有的配對及匯入介面與團隊版不同，詳見[安裝及重建說明](docs/setup.md)。

## 系統架構

```mermaid
flowchart TD
  F["AS608 指紋感測器"] --> E["ESP32"]
  E <-->|Wi-Fi| P["Windows 驗證程式"]
  C["攝影機"] --> P
  M["麥克風"] --> P
  P <-->|啟用並綁定時| T["Telegram"]
  E --> L["伺服馬達與鎖具"]
```

## 如何閱讀程式

1. 從 [main_app.py](main_app.py) 追蹤介面與驗證順序，搭配 [指紋模組](modules/finger_module.py) 確認使用者身分。
2. [人臉模組](modules/face_module.py) 以 SCRFD 定位人臉，再以 ArcFace 比對特徵。
3. [語音模組](modules/voice_module.py) 用 Vosk 核對說了什麼，用 ECAPA-TDNN 或備援引擎 Resemblyzer 判斷是誰在說話。[Telegram](modules/telegram_module.py) 啟用且使用者已綁定時，文字判定改核對當次四碼，聲紋仍須通過。
4. 對照 [門鎖通訊](modules/lock_module.py)、[Wi-Fi 設定](modules/wifi_module.py) 與 [ESP32 韌體](smartlock_esp32/smartlock_esp32.ino)，查看指令如何傳到鎖具。

## 展示與使用限制

本專題是多模態生物辨識與門鎖控制的研究原型。三種生物特徵依序核對同一身分。正常驗證流程由 Windows 控制，ESP32 依授權指令驅動 SG90，更新後的韌體設定為 5 秒後執行回鎖。

- 請由團隊監督展示，限制主控電腦的操作權。工程測試與使用者管理功能尚未設獨立管理員驗證。
- 僅在可信任的隔離網路使用。連線採 HTTP 與共用權杖，請勿用於保管貴重物品。
- 註冊前須取得同意。請依[測試及清理清單](docs/verification.md)處理影像、聲音與指紋資料。

[<img src="site.png" width="164" alt="專題展示網站 QR Code">](https://jiasyuanyang.github.io/NCUT-SmartLock/)
