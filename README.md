# SmartLock 智慧安全鎖

國立勤益科技大學 · 電子工程系實務專題

當指紋辨識出一位使用者，鏡頭前的人和說出暗號的人是否也符合這個身分？SmartLock 依序核對指紋、人臉與聲紋，由 Windows 電腦整合結果，再透過 Wi-Fi 通知 ESP32 控制門鎖。

[專題展示網站](https://ncut-smartlock-exhibit.jiasyuan-y.chatgpt.site) · [五代開發紀錄](CHANGELOG.md) · [重建與模型清單](docs/setup.md) · [測試範圍](docs/verification.md)

| 項目 | 版本與用途 |
|---|---|
| 網站展示基準 | Windows v1.0.1 Candidate，保留當時的展示紀錄 |
| 本儲存庫 | Project 5.0 原始碼審閱版，已替換裝置連線設定 |
| 最新測試封裝 | Windows v1.0.3 Candidate TkFix，跨機與硬體驗收待完成 |

## 系統架構

```mermaid
flowchart TD
  F["AS608 指紋感測器"] --> E["ESP32"]
  E <-->|Wi-Fi| P["Windows 驗證程式"]
  C["攝影機"] --> P
  M["麥克風"] --> P
  P <-->|已綁定時| T["Telegram"]
  E --> L["伺服馬達與鎖具"]
```

## 如何閱讀程式

1. 從 [main_app.py](main_app.py) 追蹤介面與驗證順序，搭配 [指紋模組](modules/finger_module.py) 確認使用者身分。
2. [人臉模組](modules/face_module.py) 以 SCRFD 定位人臉，再以 ArcFace 比對特徵。
3. [語音模組](modules/voice_module.py) 用 Vosk 核對說了什麼，用 ECAPA-TDNN 或備援引擎 Resemblyzer 判斷是誰在說話。已綁定者還須唸出 [Telegram](modules/telegram_module.py) 當次傳送的四碼。
4. 對照 [門鎖通訊](modules/lock_module.py)、[Wi-Fi 設定](modules/wifi_module.py) 與 [ESP32 韌體](smartlock_esp32/smartlock_esp32.ino)，查看指令如何傳到鎖具。

## 現場展示

掃碼查看驗證流程及測試紀錄。公開副本未附使用者資料、模型權重與 Windows 安裝包，請先閱讀重建條件。

[<img src="site.png" width="164" alt="專題展示網站 QR Code">](https://ncut-smartlock-exhibit.jiasyuan-y.chatgpt.site)
