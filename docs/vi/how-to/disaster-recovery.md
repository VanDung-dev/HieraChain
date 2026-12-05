---
title: "Độ bền dữ liệu và phục hồi sau sự cố"
description: "Cách HieraChain bảo vệ sự kiện đang chờ và phục hồi trạng thái chuỗi sau gián đoạn."
icon: material/backup-restore
---

# Độ bền dữ liệu và phục hồi sau sự cố

Repository cung cấp journaling sự kiện và phục hồi trạng thái chuỗi. Backup
database, snapshot filesystem, khôi phục khóa và mở rộng hạ tầng thuộc về
deployment.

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
Ordering Service của mọi Sub-Chain đã đăng ký ở trạng thái `ACTIVE`, và HTTP
503 khi còn service đang recovery hoặc ở trạng thái maintenance.

```python
from hierachain.error_mitigation.journal import EventJournal

journal = EventJournal(storage_dir="data/journal")
journal.log_event(event_dict)
```

## 2. Hành vi của đồng thuận sau restart

Sau restart, node nạp lại block đã lưu và phát lại các sự kiện journal đang chờ.
Kiểm tra ledger readiness trước khi nhận lưu lượng. Với PoA trong production, deployment chịu trách nhiệm thay writer bị lỗi và khôi phục ledger cùng danh tính ký. Với chia sẻ PoF, khôi phục thêm registry và lịch sử channel bên phát hành mới nhất, gồm các bản ghi thu hồi grant và rút publication, trước khi cấp phép trở lại. Xem [sao lưu khóa](../workflows/key-backup.md).

Với triển khai PostgreSQL một writer, dừng writer trước khi sao lưu phối hợp PostgreSQL và volume `data/`. Giữ lại danh tính ký, khóa tin cậy, cấu hình xác thực và các khóa cần để giải mã dữ liệu đã lưu. Khôi phục database và volume journal từ cùng bộ sao lưu, rồi chỉ khởi động một writer. Chờ `/api/ledger/ready`, sau đó dùng [endpoint trạng thái event](../modules/api.md) để tra `event_id` từng được tiếp nhận và xác nhận event đã vào block xuất hiện đúng một lần trong chain.

Sub-Chain dùng SQL đọc từng phần các block đã lưu trong lúc xác minh. Quá trình phục hồi vẫn xác minh toàn bộ lịch sử, replay các file journal còn lưu và dựng lại projection trong RAM. Đo thời gian đến khi sẵn sàng và lượng RAM cao nhất với lịch sử đại diện trước khi đặt mục tiêu khôi phục.

## 3. Trách nhiệm phục hồi của deployment

Deployment phải cung cấp và xác minh:

- backup database và filesystem;
- quy trình backup và khôi phục khóa;
- chính sách snapshot retention và rollback;
- thay thế node và mở rộng hạ tầng.

Các thao tác này cố ý không được expose thành các class tự động trong
`hierachain.error_mitigation`.

## Tài liệu liên quan

- [Xử lý lỗi và phục hồi](../workflows/error-recovery.md)
- [Module Error Mitigation](../modules/error-mitigation.md)
- [Nạp lại trạng thái chuỗi](../workflows/chain-rehydration.md)
