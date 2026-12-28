# Project 1 至 5 開發紀錄

依五份本機快照回溯整理。統計主目錄及下一層 Python、Arduino 程式，不計模型和備份。變動數為相較前版新增或內容不同的檔案數。GitHub 收錄 Project 5，沒有重建早期提交歷史。

| 版本 | 檔案數 | 變動數 | 主要變化 |
|---|---:|---:|---|
| Project 1 | 26 | — | 串接指紋、MediaPipe 與 dlib 人臉比對、Vosk 暗號及 Resemblyzer 聲紋 |
| Project 2 | 27 | 9 | 導入 SCRFD、ArcFace、ECAPA-TDNN 與語音活動偵測 |
| Project 3 | 28 | 9 | 加入遮罩比對、Telegram 四碼驗證與失敗通知 |
| Project 4 | 31 | 11 | 整合 Wi-Fi 管理、介面主題與運行紀錄 |
| Project 5 | 31 | 7 | 更新主程式、註冊模組與頁面、人臉、聲音、主題及 Wi-Fi，ESP32 韌體沿用第四版 |

## Project 5.1｜V5 修訂版

相較上述 Project 5 快照，以下兩份程式有異動。

- [Windows 主程式](main_app.py) 在可重試的指紋或語音失敗時提示 2 聲，計入失敗的一般情況提示 3 聲，每輪第 3 次計入失敗時提示 10 聲並暫停驗證。蜂鳴器指令由背景執行緒傳送，失敗後間隔 0.6 秒再試一次。
- 暫停時間依序為 60、120、240、480、600 秒，之後上限 600 秒。成功驗證後重設計數。指紋等待逾時等排除情境見[驗收說明](docs/verification.md)。
- [ESP32 韌體](smartlock_esp32/smartlock_esp32.ino) 將回鎖間隔從 3 秒調為 5 秒。團隊調整了外部 Wi-Fi 連線設定，公開副本保留占位符。更新 Windows 程式不會更新 ESP32。

## Windows 發行紀錄

| 日期 | 版本 | 內容 |
|---|---|---|
| 2026-12-28 | [v1.0.4 Public](https://github.com/JiasyuanYang/NCUT-SmartLock/releases/tag/v1.0.4-public) | 獨立安裝目錄、使用者輸入裝置憑證、另行匯入兩個 ONNX 模型 |
| 2026-12-27 | v1.0.4 Stable | 團隊使用的 Project 5.1 封裝，保留已驗收的主程式，更新安裝檔及捷徑名稱 |
| 早期版本 | v1.0.3 TkFix、v1.0.1 | 分別為舊版封裝修正與早期展示紀錄 |

版本變動不代表辨識率提升。請分別查閱團隊版與公開版的驗證範圍。
