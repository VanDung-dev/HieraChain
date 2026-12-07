---
title: "Adapters Module"
description: "Các adapter cơ sở dữ liệu SQLite, PostgreSQL và Redis trong hierachain/adapters/database/."
icon: material/vector-polyline
---

# Adapters Module (`hierachain/adapters/*`)

## 1. Tổng quan

Module `adapters` cung cấp lớp lưu trữ bền vững cho HieraChain. Hệ thống cốt lõi định nghĩa giao diện chung cho các thao tác cơ sở dữ liệu, cho phép quản trị viên lựa chọn hoặc chuyển đổi cơ sở dữ liệu mà không cần thay đổi logic nghiệp vụ hay mã đồng thuận.

### Vai trò chính

* Chuẩn hóa thao tác đọc và ghi dữ liệu cho chuỗi, khối, sự kiện, bằng chứng và trạng thái thực thể.
* Hỗ trợ nhiều môi trường, với PostgreSQL là mặc định và SQLite là backend được chọn rõ ràng.
* Đảm bảo phân lập dữ liệu và kiểm tra tính hợp lệ của đầu vào trên các hệ quản trị cơ sở dữ liệu.

## 2. Các adapter cơ sở dữ liệu hiện có

Toàn bộ adapter lưu trữ nằm tại `hierachain/adapters/database/`.
Giao diện chung của các adapter được định nghĩa trong `contract.py`. Tệp `sql_types.py` mô tả các thao tác adapter cần ở trình điều khiển SQL và cấu trúc block, chain đã lưu. Tệp `redis_types.py` mô tả các lệnh Redis đồng bộ mà adapter sử dụng.

### 2.1 SQLite Database Adapter (`sqlite_adapter.py`)

Adapter được chọn rõ ràng cho triển khai cục bộ. PostgreSQL lỗi không tự chuyển sang SQLite.

* Công nghệ: SQLite3 qua `sqlite3` và `hierachain/adapters/database/base/sql_adapter.py` (`SQLBase`).
* Lược đồ dữ liệu: Khởi tạo qua `sqlite_schema.py`, tạo các bảng `chains`, `blocks`, `events`, `proofs` và `chain_state`.
* Điểm mạnh: Lưu trong tệp và ghi nguyên tử mà không cần dịch vụ cơ sở dữ liệu riêng.
* Chỉ mục: Bao phủ ID event, ID thực thể, loại event, thời điểm, tên chuỗi và hash của block. Block còn có ràng buộc duy nhất trên `(chain_name, index)`.

### 2.2 PostgreSQL Database Adapter (`postgres_adapter.py`)

Adapter cơ sở dữ liệu quan hệ cho các triển khai đa node và doanh nghiệp.

* Công nghệ: PostgreSQL với cơ chế connection pooling.
* Lược đồ dữ liệu: Khởi tạo qua `postgres_schema.py` cho cùng các bản ghi ledger như SQLite, dùng kiểu cột và chỉ mục của PostgreSQL.
* Điểm mạnh: Khả năng ghi đồng thời lớn, quản lý kết nối hiệu quả, hỗ trợ công cụ sao lưu doanh nghiệp.
* `_execute_get_proof_history` được override với placeholder `%s` của PostgreSQL; dạng `?` kiểu SQLite kế thừa sẽ lỗi trên driver này.
* `__str__`/`__repr__` che password nhúng trong `database_url`.
* Truy vấn dùng index event SQL; adapter không tự cấu hình partitioning.

### 2.3 Redis Database Adapter (`redis_adapter.py`)

Có hai adapter Redis. `RedisStorageAdapter` hỗ trợ tra cứu phụ và thao tác registry. HieraChain chọn `RedisLedgerAdapter` trong `redis_ledger.py` cho `HRC_STORAGE_BACKEND=redis`.

* Công nghệ: Redis qua thư viện `redis-py`.
* Dữ liệu phụ dùng hash cho metadata chuỗi, bản ghi JSON cho event được lập chỉ mục và danh sách cho lịch sử proof.
* Adapter ledger thêm block có chữ ký vào danh sách riêng của từng chuỗi và đọc event từ các block đó. Adapter kiểm tra cấu hình AOF, fsync, chính sách thu hồi bộ nhớ và phục hồi trên Redis primary trước khi chấp nhận ghi. Xem [điều kiện Redis ledger](./storage.md#redis-ledger).

## 3. So sánh các adapter

| Đặc điểm | SQLiteAdapter | PostgresAdapter | RedisLedgerAdapter |
| :--- | :--- | :--- | :--- |
| Loại lưu trữ | File quan hệ | Máy chủ quan hệ | Key-value trong bộ nhớ |
| Triển khai phổ biến | Lưu trữ cục bộ trên một máy | Lưu trữ quan hệ dùng chung | Lưu ledger trên Redis primary đã cấu hình ghi bền |
| Cách truy vấn | SQL | SQL | Duyệt danh sách block chính thức |
| Tính bền vững | Commit của SQLite | Commit của PostgreSQL | AOF với fsync sau mỗi lần ghi |
| Dịch vụ bên ngoài | Không | PostgreSQL | Redis |

## 4. Cấu hình và sử dụng

### Cấu hình qua settings

Thiết lập backend lưu trữ bằng biến môi trường:

```bash
# Available backends: sqlite, postgres, redis, memory
export HRC_STORAGE_BACKEND=sqlite
export DATABASE_URL="sqlite:///data/ledger.db"

# Or for PostgreSQL
# export HRC_STORAGE_BACKEND=postgres
# export DATABASE_URL="postgresql://user:pass@localhost:5432/hierachain"
```

### Sử dụng trong mã nguồn

#### Sử dụng SQLite

```python
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

adapter = SQLiteAdapter("data/ledger.db")
stats = adapter.get_chain_statistics("supply_chain_ledger")
print(f"Total blocks: {stats['total_blocks']}")
```

#### Sử dụng PostgreSQL

```python
from hierachain.adapters.database.postgres_adapter import PostgresAdapter

adapter = PostgresAdapter(database_url="postgresql://user:pass@localhost:5432/hierachain")
stats = adapter.get_chain_statistics("supply_chain_ledger")
print(f"Total blocks: {stats['total_blocks']}")
```

#### Sử dụng Redis

```python
from hierachain.adapters.database.redis_adapter import RedisStorageAdapter

adapter = RedisStorageAdapter(host="localhost", port=6379, db=0)
stats = adapter.get_chain_statistics("supply_chain_ledger")
print(f"Total blocks: {stats['total_blocks']}")
```

## 5. Bảo mật và xác thực

### Ngăn chặn lỗi Path Traversal

API tạo chuỗi giới hạn tên chuỗi ở chữ cái, chữ số, dấu gạch dưới và dấu gạch ngang. `SQLiteAdapter` từ chối đường dẫn cơ sở dữ liệu chứa `..`. Hãy cấu hình vị trí cơ sở dữ liệu qua phần thiết lập triển khai đáng tin cậy.

### Ghi log an toàn

Adapter ghi nhận truy vấn và sự kiện kết nối qua `SecureLogger`, tự động ẩn thông tin đăng nhập, token xác thực và dữ liệu nghiệp vụ nhạy cảm.

## 6. Bảo trì và lưu giữ dữ liệu

* `HRC_SQL_RETENTION_DAYS` không được `hierachain/config/settings.py` đọc và không có worker retention runtime sử dụng. Không có cơ chế tự xóa lịch sử event nào gắn với tên này.
* Nhật ký và journal: Nhật ký nhị phân và dữ liệu kiểm toán lỗi sử dụng `hierachain/core/parquet_log.py` và `hierachain/error_mitigation/journal.py`, tách rời việc lưu trữ chuỗi khỏi hệ thống log chẩn đoán.

## Liên quan

* [Storage Module](./storage.md)
* [Tham chiếu cấu hình](../reference/config.md)
* [Tổng quan bảo mật](./security.md)

Khi dùng adapter trực tiếp, bên gọi quản lý kết nối và gọi `close()` sau khi dùng xong.
