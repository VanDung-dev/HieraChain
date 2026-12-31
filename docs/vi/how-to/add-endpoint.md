---
title: "Thêm API Ledger Endpoint"
description: "Các bước để thêm một endpoint mới vào API Ledger, kết nối schema/handler và kiểm thử nhanh với curl."
icon: material/plus-network
---

# Thêm API Ledger Endpoint

## Mục tiêu

Hướng dẫn từng bước để thêm một endpoint mới vào FastAPI router (Ledger) của HieraChain, bao gồm định nghĩa Pydantic schema, viết handler, cập nhật router và kiểm thử nhanh bằng `curl`.

## Bước 1: Chuẩn bị Schema (tùy chọn)

* Mở `hierachain/api/ledger/schemas.py`.
* Thêm một lớp Pydantic nếu endpoint cần payload mới, ví dụ:

```python
class PingRequest(BaseModel):
    message: str


class PingResponse(BaseModel):
    ok: bool
    echo: str
```

## Bước 2: Thêm Handler trong Router

* Tạo module cạnh các module hiện có, ví dụ `hierachain/api/ledger/ping.py`, với router riêng. Nếu endpoint thuộc nhóm đã có, thêm route vào module đó (`chains.py`, `events.py`, `entities.py`).

```python
from fastapi import APIRouter

from hierachain.api.ledger.schemas import PingRequest, PingResponse

router = APIRouter(tags=["HieraChain"])


@router.post("/ping", response_model=PingResponse)
async def ping(req: PingRequest) -> PingResponse:
    return PingResponse(ok=True, echo=req.message)
```

* Đăng ký router trong `hierachain/api/ledger/router.py`, nơi thêm tiền tố `/api/ledger`:

```python
from hierachain.api.ledger.ping import router as ping_router

ledger_router.include_router(ping_router)
```

Để truy cập ledger, dùng `Depends(get_hierarchy_manager)` từ `hierachain/api/ledger/depds.py`. Khi bật xác thực, server kiểm tra mọi request có key hợp lệ nhưng không kiểm tra key được làm gì: thêm `Depends(require_chain_read)` hoặc `Depends(require_chain_write)` từ `hierachain/api/ledger/access.py` cho route đọc hoặc ghi Sub-Chain.

## Bước 3: Khởi chạy Server và Kiểm thử Nhanh

```bash
python -m hierachain
```

Mở `http://localhost:2661/docs` để thử nghiệm trên Swagger UI hoặc sử dụng `curl`:

```bash
curl -s -X POST http://localhost:2661/api/ledger/ping \
  -H 'Content-Type: application/json' \
  -d '{"message":"hello"}'
```

Nếu xác thực API Key được bật (môi trường production), hãy thêm header tương ứng với `settings.API_KEY_NAME`:

```bash
-H 'X-API-Key: <your-key>'
```

## Bước 4: Liên kết Tài liệu

* Mô tả endpoint trong `docs/en/reference/api-ledger.md` và `docs/vi/reference/api-ledger.md`.
* Thêm trang mới vào điều hướng trong cả `zensical.toml` và `zensical.vi.toml`.

## Ghi chú Mở rộng

* Sử dụng tên đường dẫn, tham số và response model rõ ràng.
* Xử lý lỗi bằng `HTTPException` (400/404/500) với thông điệp minh bạch.
* Viết test bằng `pytest` cho hành vi mới.

## Tài liệu Liên quan

* API Module: [API](../modules/api.md)
* API Ledger Reference: [API Ledger](../reference/api-ledger.md)
* Cấu hình: [Config](../reference/config.md)
