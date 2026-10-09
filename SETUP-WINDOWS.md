# Chuyển máy chủ sang Windows

Máy chủ Windows chạy: **Kho media · ElevenLabs · TikTok (điện thoại Android cắm USB) · dựng video**.
Giọng đọc nội bộ VieNeu + soát lỗi Whisper (mlx) chỉ chạy trên Mac chip M — trên Windows tab đó tự tắt,
đọc giọng dùng ElevenLabs.

## 1. Lấy code

```powershell
winget install --id Git.Git -e
git clone https://github.com/hieunv12/review-voice.git C:\ReviewVoice
cd C:\ReviewVoice
```

## 2. Cài đặt (1 lệnh)

Mở **PowerShell → Run as administrator** (để mở tường lửa cho điện thoại vào được):

```powershell
cd C:\ReviewVoice
powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -AutoStart
```

Script tự cài `uv` (Python 3.12), `ffmpeg`, `adb` qua winget, tạo `.venv`, mở cổng 8765 trong tường lửa,
và (với `-AutoStart`) cho máy chủ tự chạy mỗi lần đăng nhập Windows. Chạy lại bao nhiêu lần cũng được.
Nếu báo “chưa thấy lệnh …” → mở cửa sổ PowerShell **mới** rồi chạy lại.

## 3. Chạy

```
start-server.cmd          (bấm đúp cũng được — tự khởi động lại nếu bị tắt)
```

Cửa sổ hiện địa chỉ: máy này `http://127.0.0.1:8765`, điện thoại cùng Wi-Fi `http://<IP-máy>:8765`.
iPhone: mở bằng Safari → Chia sẻ → **Thêm vào MH chính**.

## 4. Mang dữ liệu từ máy Mac sang

Chép các mục sau (USB / Google Drive / mạng LAN) vào **cùng vị trí** trong `C:\ReviewVoice`:

| Mục | Có gì | Ghi chú |
|---|---|---|
| `.env` | key ElevenLabs cũ | không có trên git |
| `work\eleven\` | danh sách API key ElevenLabs + thông báo | **chứa key thật — giữ kín** |
| `work\tiktok_post\` | danh sách video TikTok, lịch đăng, cài đặt | |
| `lexicon.json`, `voices\` | từ điển phát âm, giọng Adam | đã có trên git |
| Kho media `work\media\` | toàn bộ file đã tải lên | xem bên dưới |

**Kho media** (có thể rất nặng): chép nguyên thư mục `work/media` của Mac sang ổ lớn trên Windows,
VD `D:\ReviewMedia`. Rồi vào **Kho media → ⚙ Nơi lưu** → chọn `D:\ReviewMedia` → **bỏ chọn**
“Chuyển toàn bộ dữ liệu hiện có sang” → Lưu. App dùng luôn kho đó (đủ thư mục, ảnh nhỏ, bản xem trước).
Muốn kho mới trống thì chọn thư mục trống là được.

`config.json` (nơi lưu kho) là cài đặt riêng từng máy — **không** chép từ Mac sang.

## 5. Điện thoại Android để tự đăng TikTok

Cắm USB vào máy Windows → trên điện thoại bật **Gỡ lỗi USB** → bấm **Cho phép** khi hỏi.
Kiểm tra: `adb devices` phải thấy máy ở trạng thái `device`. Tab TikTok hiện tên máy ở góc trên.

## Cập nhật code về sau

```powershell
cd C:\ReviewVoice
git pull
powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1
```
rồi tắt cửa sổ máy chủ, mở lại `start-server.cmd`.
