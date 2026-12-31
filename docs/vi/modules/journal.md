---
title: "Journal Module"
description: "Ghi nhật ký sự kiện bền vững cho ledger phân cấp."
icon: material/bug
---

# Journal Module (`hierachain/journal/*`)

## 1. Tổng quan

Package `journal` cung cấp ghi nhật ký sự kiện bền vững. Khôi phục vận hành vẫn thuộc về tầng deployment.

## 2. Nhật ký sự kiện (`journal.py`)

`EventJournal` cung cấp khả năng lưu trữ ghi trước:

1. Ghi bền vững: Ghi tiếp record Arrow có frame kèm CRC32 và fsync xuống đĩa trước khi block hoàn tất; frame cũ không có checksum và Parquet cũ vẫn đọc được. Khi khởi động, quá trình sửa chữa cắt tại frame hỏng đầu tiên, và các archive đã xoay vòng mà mọi bản ghi đều đã được xác nhận sẽ bị dọn khi tắt.
2. Thực thi schema: Đảm bảo mọi bản ghi nhật ký khớp với schema sự kiện bắt buộc.
3. Khả năng phát lại: Phát lại các sự kiện đã ghi từ đĩa vào hàng đợi sắp xếp khi nút khởi động lại.

```python
from hierachain.journal.journal import EventJournal

journal = EventJournal(storage_dir="data/journal")
journal.log_event(event_dict)
```

`read_since(cursor=None)` flush writer đang hoạt động và chỉ fsync khi trạng thái tệp chưa xác định hoặc đã thay đổi. Append thành công đã fsync trước khi `log_event()` trả về; frame của thread khác còn chờ fsync được để cho lần đọc sau. Phương thức đọc frame bền vững và trả `(records, (inode, byte_offset))`. Lần đầu quét lịch sử, gồm cả Parquet cũ; các lần sau đọc frame Arrow mới và theo file rotation. File đang hoạt động bị mất, file cursor bị mất hoặc bị cắt ngắn, frame hỏng hoặc lỗi fsync khi cần đồng bộ khiến read-back thất bại. Mỗi lần gọi vẫn liệt kê tên archive, nên chi phí phụ thuộc số archive cùng với số record mới.

Mỗi lần ghi lưu offset bắt đầu. Nếu ghi hoặc fsync frame thất bại, journal cắt file về offset đó và fsync phần cắt trước khi cho phép lần ghi tiếp theo. Các lần ghi đồng thời dùng chung một lần fsync, nên fsync lỗi sẽ cắt về frame đầu tiên của nhóm và từ chối mọi event trong nhóm. Nếu thao tác cắt hoặc fsync phần cắt thất bại, writer bị vô hiệu hóa và từ chối ghi cho đến khi được mở lại qua `_open_journal()` hoặc journal được clear. Mở lại cùng instance sẽ reset cờ poison; khi khởi động, journal cũng sửa phần cuối chưa hoàn chỉnh của file đang hoạt động. Replay liệt kê archive legacy trước các file xoay vòng có timestamp và sắp xếp các file xoay vòng theo timestamp tăng dần.

Journal fsync các entry thư mục sau khi tạo và xoay tệp. Frame mới giữ kiểu của `details` và tập field gốc trong binary envelope để registration domain và retry theo ID ổn định được khôi phục đúng. Reader mới đọc được envelope cũ và archive Parquet legacy; reader cũ không hiểu envelope mở rộng nên cần nâng cấp reader trước khi ghi định dạng mới. Metadata không được lưu trong registration lịch sử không thể tái tạo. Mỗi đường dẫn journal cần một process sở hữu; xem [quyền sở hữu journal cục bộ](../consensus/ordering.md#local-journal-ownership).

Journal duyệt thư mục và mở tệp qua descriptor với cờ no-follow để từ chối symlink.

## Tài liệu liên quan

* [Module Adapters](./adapters.md)
* [Module Core](./core.md)
* [Ordering](../consensus/ordering.md)
