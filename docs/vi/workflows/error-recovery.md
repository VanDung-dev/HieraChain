---
title: "Xử lý lỗi và phục hồi"
description: "Xác thực runtime và ghi nhật ký sự kiện bền vững."
icon: material/alert-decagram
---

# Xử lý lỗi và phục hồi

HieraChain giữ trách nhiệm phục hồi gần với component sở hữu trạng thái:
`EventJournal` bảo vệ các sự kiện đang chờ, còn `OrderingRecovery` phát
lại chúng sau restart. Snapshot và phục hồi hạ tầng thuộc về deployment, không
phải các service tự động trong package này.

## Luồng runtime

```mermaid
flowchart TD
    EVENT["Pending journal event"] --> JOURNAL["EventJournal\nwrite before ordering"]
    JOURNAL --> RECOVERY["OrderingRecovery\nreplay after restart"]
    RECOVERY --> VALIDATE["Validate before ordering"]
```

Đây là các luồng riêng do từng component phụ trách. `OrderingRecovery` phát lại các mục trong journal.

## Độ bền sự kiện

`EventJournal` ghi các sự kiện đang chờ trước khi ordering. Sau khi
restart, ordering service có thể phát lại các entry trong journal và xác thực
chúng trước khi đưa trở lại pipeline sự kiện.

Ordering service ghi các quyết định từ chối vào journal riêng trước khi báo
trạng thái `rejected`. Khi phục hồi, service nạp các quyết định này và bỏ qua
những sự kiện tương ứng. Với bản ghi mới chưa có quyết định, recovery dùng
thời điểm tiếp nhận đã lưu và ghi bền vững kết quả từ chối trước khi tiếp tục.
Lỗi do thành phần xác thực phụ thuộc chưa sẵn sàng sẽ dừng recovery. Bản ghi cũ
chưa có thời điểm tiếp nhận tiếp tục dùng quy tắc replay cũ. Watchdog dựng lại
queue và batch đang chờ từ dữ liệu bền vững sau khi processor gặp lỗi.
Giữ cả hai journal cùng nhau khi sao lưu và khôi phục.

Nếu thao tác ghi lỗi sau khi đã ghi một phần frame, journal cắt file về offset
ban đầu của frame và fsync phần sửa chữa trước khi chấp nhận lần ghi tiếp theo.
Nếu không xác nhận được việc sửa chữa, journal từ chối các lần ghi sau cho đến
khi được đóng và mở lại thành instance mới; bước khởi động sẽ sửa phần cuối
chưa hoàn chỉnh của file đang hoạt động.

```python
from hierachain.error_mitigation.journal import EventJournal

journal = EventJournal(storage_dir="data/journal")
journal.log_event(event_dict)
```

## Phục hồi vận hành

Backup database, snapshot filesystem, khôi phục khóa và mở rộng hạ tầng phải do
môi trường deployment cung cấp. Repository không tuyên bố có rollback tự động,
khôi phục backup, transport mạng dự phòng hoặc autoscaling node thông qua các
class trong `error_mitigation`.

## Tài liệu liên quan

- [Nạp lại trạng thái chuỗi](./chain-rehydration.md): Tải lại toàn bộ chuỗi từ DB
- [Module Error Mitigation](../modules/error-mitigation.md): Ghi nhật ký bền vững
