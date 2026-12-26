import sounddevice as sd

print("=== 可用的音訊裝置 ===")
print(sd.query_devices())
print("\n預設輸入裝置編號：", sd.default.device[0])