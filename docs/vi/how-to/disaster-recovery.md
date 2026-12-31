---
title: "Độ bền dữ liệu và phục hồi sau sự cố"
description: "Cách HieraChain bảo vệ sự kiện đang chờ và phục hồi trạng thái chuỗi sau gián đoạn."
icon: material/backup-restore
---

# Độ bền dữ liệu và phục hồi sau sự cố

Package cung cấp journaling sự kiện, phục hồi trạng thái chuỗi và lệnh sao lưu
ngoại tuyến cho thư mục dữ liệu. Sao lưu PostgreSQL và Redis, bản sao ở nơi khác
và mở rộng hạ tầng thuộc về deployment.

## 1. Ghi nhật ký sự kiện

`EventJournal` ghi các sự kiện đang chờ trước khi chúng đi vào ordering
service. Cơ chế này bảo vệ sự kiện khi ứng dụng crash hoặc hệ điều hành tắt đột
ngột.

Mỗi event được ghi nối tiếp và fsync đồng bộ trước khi đưa vào hàng đợi. Fsync
luôn được bật và không thể tắt qua cấu hình. Khi khởi động, recovery replay các
entry journal và ghi event đã khôi phục vào block storage trước khi Ordering
Service hoạt động. Frame cuối chưa hoàn chỉnh trong journal đang hoạt động sẽ
bị cắt bỏ trước khi ghi entry mới. Frame hoàn chỉnh nhưng chứa Arrow data lỗi
khiến recovery thất bại; lỗi replay, chứng thực hoặc xử lý block giữ Ordering
Service ở `MAINTENANCE` cho đến khi recovery thành công.

Trong lúc khởi động, kiểm tra `GET /api/ledger/ready`. Endpoint trả HTTP 200 khi
database phản hồi, thư mục dữ liệu ghi được và còn đủ chỗ trống, các journal
hoạt động tốt, registry đã phục hồi và Ordering Service của mọi Sub-Chain đã
đăng ký ở trạng thái `ACTIVE`. Ngược lại, endpoint trả HTTP 503 và `checks` nêu
phần đang lỗi.

```python
from hierachain.journal.journal import EventJournal

journal = EventJournal(storage_dir="data/journal")
journal.log_event(event_dict)
```

## 2. Hành vi của đồng thuận sau restart

Sau restart, node nạp lại block đã lưu và phát lại các sự kiện journal đang chờ.
Kiểm tra ledger readiness trước khi nhận lưu lượng. Với PoA trong production, deployment chịu trách nhiệm thay writer bị lỗi và khôi phục ledger cùng danh tính ký. Với chia sẻ PoF, khôi phục thêm registry và lịch sử channel bên phát hành mới nhất, gồm các bản ghi thu hồi grant và rút publication, trước khi cấp phép trở lại. Xem [sao lưu khóa](../workflows/key-backup.md).

Với triển khai PostgreSQL một writer, dừng writer trước khi sao lưu phối hợp PostgreSQL và volume `data/`. Giữ lại danh tính ký, khóa tin cậy, cấu hình xác thực và các khóa cần để giải mã dữ liệu đã lưu. Khôi phục database và volume journal từ cùng bộ sao lưu, rồi chỉ khởi động một writer. Chờ `/api/ledger/ready`, sau đó dùng [endpoint trạng thái event](../modules/api.md) để tra `event_id` từng được tiếp nhận và xác nhận event đã vào block xuất hiện đúng một lần trong chain.

Sub-Chain dùng SQL đọc từng phần các block đã lưu trong lúc xác minh. Quá trình phục hồi vẫn xác minh toàn bộ lịch sử, replay các file journal còn lưu và dựng lại projection trong RAM. Đo thời gian đến khi sẵn sàng và lượng RAM cao nhất với lịch sử đại diện trước khi đặt mục tiêu khôi phục.

## 3. Sao lưu và khôi phục thư mục dữ liệu

Dừng server, rồi sao chép các file bền vững vào một thư mục trống:

```bash
hrc node backup --data-dir ./data --out ./backup
hrc node restore --backup ./backup --data-dir ./restored-data
```

Bản sao lưu chứa database SQLite, journal, snapshot và `config.yaml` trong thư mục
dữ liệu. Lệnh còn sao chép identity của node, bản đồ khóa tin cậy, file API key và
`.env` khi chúng nằm ngoài thư mục đó, nên hãy bảo vệ bản sao lưu như chính các
khóa. `manifest.json` ghi hash SHA-256 của từng file; lệnh khôi phục kiểm tra hash
trước và sau khi sao chép, trừ khi đặt `--no-verify`.

Lệnh khôi phục chỉ ghi vào thư mục trống. File identity, key và `.env` được đặt
trong `external/` của thư mục đó; hãy tự chuyển chúng về đường dẫn đã cấu hình.
Lệnh này không sao lưu PostgreSQL hoặc Redis; hãy dùng công cụ riêng của chúng khi
node đang dừng và giữ bản đó cùng với bản sao lưu này.

## 4. Trách nhiệm phục hồi của deployment

Deployment phải cung cấp và xác minh:

- backup PostgreSQL hoặc Redis và bản sao ở nơi khác;
- quy trình backup và khôi phục khóa;
- chính sách snapshot retention và rollback;
- thay thế node và mở rộng hạ tầng.

## Tài liệu liên quan

- [Xử lý lỗi và phục hồi](../workflows/error-recovery.md)
- [Module Error Mitigation](../modules/journal.md)
- [Nạp lại trạng thái chuỗi](../workflows/chain-rehydration.md)
