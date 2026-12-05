---
title: API Ledger
description: "Tài liệu REST API Ledger của HieraChain: endpoint, schema, ví dụ request/response, và các trường hợp lỗi."
icon: material/numeric-1-circle
---

# API Ledger

## Mục đích

Mô tả các endpoint REST trong phiên bản API Ledger dùng để tương tác với HieraChain: quản lý chuỗi, ghi sự kiện, gửi bằng chứng (proof), truy vết thực thể, thống kê và truy xuất block.

Các ví dụ gửi event bằng `curl` chưa có chữ ký dùng cho môi trường phát triển. Cả hai endpoint gửi event yêu cầu payload có chữ ký trong production. Xem [Ký request gửi event](#signing-event-requests).

#### Phụ lục: Ví dụ Gửi Sự kiện kèm IPFS

Khi doanh nghiệp cần lưu trữ các tệp tin lớn (hợp đồng PDF, ảnh sản phẩm) mà không muốn làm phình to blockchain:

1. Mã hóa và tải dữ liệu lên thông qua tích hợp IPFS đã cấu hình, rồi giữ lại `cid`, `nonce` và metadata AAD nếu có.
2. Gửi tham chiếu qua `details_cid`, `details_nonce` và `details_metadata` nếu đã dùng metadata. Chỉ dùng `details` khi lưu nội tuyến. Request có cả `details` và `details_cid` trả về HTTP 422.

```bash
curl -X POST "http://localhost:2661/api/ledger/chains/supply_chain/events" \
     -H "Content-Type: application/json" \
     -H "X-API-Key: your_api_key" \
     -d '{
       "entity_id": "CONTRACT-2024-001",
       "event_type": "contract_signed",
       "details_cid": "QmXoypizjW3WknFiJnKLwHCnL72vedxjQkDDP1mXWo6uco",
       "details_nonce": "a1b2c3d4e5f6789012345678"
     }'
```

Ledger ghi nhận CID và metadata của event. Việc tải dữ liệu phụ thuộc vào node IPFS đã cấu hình. Để giải mã, cần đúng khóa, nonce và AAD đã dùng ban đầu. Xem [lưu trữ IPFS](../workflows/ipfs-storage.md).

## Tổng quan endpoint

```mermaid
sequenceDiagram
    participant Client
    participant API as API Ledger
    participant Sub as Sub-Chain
    participant Main as Main Chain

    Client->>API: POST /api/ledger/chains/{chain_name}/create
    API->>Sub: Initialize Sub-Chain
    API-->>Client: 201 Created

    Client->>API: POST /api/ledger/chains/{chain_name}/events
    API->>Sub: Add event to ordering service
    Sub->>Sub: Journal and enqueue event
    API-->>Client: 200 OK (Event ID accepted for ordering)
    Note over Sub: Background batching, block finalization, and persistence happen later

    Client->>API: POST /api/ledger/chains/{chain_name}/submit-proof
    API->>Sub: Get Proof
    Sub->>Main: Submit Proof (Data Anchoring)
    Main-->>Sub: Confirm
    API-->>Client: 200 OK (Proof ID)
```

* GET `/api/ledger/health`: Liveness.
* GET `/api/ledger/ready`: Readiness khởi tạo/phục hồi hierarchy; HTTP 503 khi chưa khả dụng.
* GET `/api/ledger/chains`: Liệt kê Main Chain và các Sub-Chain mà bên gọi có quyền đọc.
* POST `/api/ledger/chains/{chain_name}/create`: Tạo Sub-Chain với query parameter tùy chọn `chain_type` (mặc định `generic`). Khi bật xác thực, key cần có `chains` và `chains:manage`. Trả về `201` nếu tạo mới hoặc `200` nếu chain đã tồn tại.
* POST `/api/ledger/chains/{chain_name}/events`: Thêm sự kiện vào Sub-Chain. Yêu cầu quyền `events`; `user_id` từ API key đã xác thực trở thành `submitted_by`, cặp `sender`/`signature` nếu có được xác minh trên payload canonical của request. Production từ chối event không ký bằng HTTP 422.
* POST `/api/ledger/channels/{channel_id}/organizations/{org_id}/events`: Thêm sự kiện vào channel bằng user của API key đã xác thực và role ghi đã đăng ký trong organization.
* POST `/api/ledger/chains/{chain_name}/submit-proof`: Gửi proof từ Sub-Chain lên Main Chain.
* GET `/api/ledger/chains/{chain_name}/stats`: Lấy thống kê chuỗi.
* GET `/api/ledger/chains/{chain_name}/blocks?limit=10&offset=0&resolve_cid=false`: Lấy danh sách block (có phân trang). Nếu `resolve_cid=true`, tự động tải dữ liệu chi tiết từ IPFS.
* GET `/api/ledger/chains/{chain_name}/blocks/{index_or_hash}`: Lấy chi tiết một block cụ thể.
* GET `/api/ledger/entities/{entity_id}/trace[?chain_name=...&resolve_cid=false]`: Truy vết sự kiện trong các Sub-Chain có quyền đọc. Mỗi sự kiện có trường `chain` chỉ chuỗi nguồn, và `chains` liệt kê các Sub-Chain có sự kiện khớp. Nếu `resolve_cid=true`, giải mã chi tiết sự kiện từ IPFS.

## Gửi Sự kiện vào Channel

Gửi sự kiện vào channel và organization đã được provision trong `HierarchyManager` đang hoạt động. API key cần có quyền `events`. Server dùng `user_id` đã xác thực từ API key làm người gửi và kiểm tra role đã đăng ký của user trong organization theo write policy của channel; trường `sender` do caller gửi không quyết định membership hoặc role.

```bash
curl -X POST "http://localhost:2661/api/ledger/channels/supply_chain/organizations/acme/events" \
     -H "Content-Type: application/json" \
     -H "X-API-Key: your_api_key" \
     -d '{
       "entity_id": "PRODUCT-2024-001",
       "event_type": "production_start",
       "details": {"batch": "BATCH-001"}
     }'
```

Channel không tồn tại trả về `404`; thiếu user đã xác thực hoặc user không có write role phù hợp trong organization trả về `403`. Phải bật xác thực API key và key cần có quyền `events`. `HierarchyManager` đang hoạt động phải khôi phục channel cùng member registry từ storage bền vững đã cấu hình, hoặc các registry phải được provision trong bộ nhớ trước request. Channel được quản lý bằng SQLite, PostgreSQL hoặc `RedisLedgerAdapter` lưu event đang chờ và block có chữ ký trong stream append-only riêng. ACK xác nhận đã tiếp nhận event. Block hoàn tất khi batch đủ kích thước, hết thời gian chờ hoặc có yêu cầu finalize tường minh. Ghi event không ghi lại toàn bộ registry. Backend memory chỉ tồn tại trong process.

Gửi `event_id` để retry event vào channel. Cùng user đã xác thực và organization có thể gửi lại cùng event và nhận lại ID ban đầu. Bản ghi ledger mới kích hoạt thông báo WebSocket. Channel gán timestamp tiếp nhận khi lưu. Dùng lại ID với nội dung lưu khác trả về `409`.

## Schema chính (trích từ `hierachain/api/ledger/schemas.py`)

* `EventRequest`

    * `entity_id: str`
    * `event_type: str`
    * `event_id: str | None` (Khóa idempotency do client cung cấp; gửi lại nội dung không đổi để tái sử dụng)
    * `timestamp: float | None` (Thời gian event do client cung cấp; gửi lại giá trị gốc khi retry kèm `event_id`)
    * `details: dict[str, Any] | None` (On-chain data)
    * `details_cid: str | None` (Off-chain CID reference)
    * `details_nonce: str | None` (Encryption nonce)
    * `details_metadata: dict[str, Any] | None`
    * `sender: str | None`
    * `signature: str | None`

* `EventResponse`

    * `success: bool`
    * `message: str`
    * `event_id: str | None`

* `ChainInfoResponse`

    * `name: str`
    * `type: str` ("main" | "sub")
    * `block_count: int`
    * `latest_block_hash: str | None`

* `ProofSubmissionResponse`

    * `success: bool`
    * `message: str`
    * `proof_id: str | None`

* `EntityTraceResponse`

    * `entity_id: str`
    * `chains: list[str]`
    * `events: list[dict[str, Any]]`

* `ChainStatsResponse`

    * `chain_name: str`
    * `total_blocks: int`
    * `total_events: int`
    * `proof_count: int | None`
    * `registered_sub_chains: int | None`

## Ký request gửi event {#signing-event-requests}

Truyền `KeyPair` Ed25519 của ứng dụng để tạo request. Ký body đã qua xác thực schema, gồm `sender` và bỏ trường `signature`. Gửi kết quả bằng API key có quyền ghi tương ứng.

```python
from time import time
from uuid import uuid4

from hierachain.api.ledger.schemas import EventRequest
from hierachain.security.security_utils import KeyPair
from hierachain.security.verify.signature_verifier import SignatureVerifier


def build_signed_event(signing_key: KeyPair) -> dict:
    request = EventRequest(
        entity_id="PRODUCT-2024-001",
        event_type="quality_check",
        event_id=str(uuid4()),
        timestamp=time(),
        details={"result": "passed"},
        sender=signing_key.public_key,
    ).model_dump(exclude_none=True)
    request["signature"] = signing_key.sign(SignatureVerifier.get_canonical_bytes(request))
    return request
```

Gửi dictionary trả về dưới dạng JSON đến endpoint event. Giữ nguyên dictionary đã ký để gửi lại với cùng `event_id` và `timestamp`.

## Ví dụ sử dụng

Giả định server đang chạy tại `http://localhost:2661`:

### 1. Health check

```bash
curl -s http://localhost:2661/api/ledger/health
```

### 2. Tạo Sub-Chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/supply_chain/create
```

Phản hồi (201):

```json
{
  "success": true,
  "message": "Sub-chain 'supply_chain' created successfully",
  "chain_name": "supply_chain"
}
```

### 3. Thêm sự kiện vào Sub-Chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/supply_chain/events \
  -H "Content-Type: application/json" \
  -d '{
        "entity_id": "PROD-001",
        "event_type": "production_complete",
        "details": {"quantity": 100}
      }'
```

Phản hồi:

Event ID dưới đây là giá trị minh họa; ID được tạo có 32 ký tự thập lục phân viết thường.

```json
{
  "success": true,
  "message": "Event queued for chain 'supply_chain'",
  "event_id": "a1b2c3d4e5f67890a1b2c3d4e5f67890"
}
```

Phản hồi xác nhận sự kiện đã được ghi journal và đưa vào hàng đợi Ordering; tạo block và lưu block diễn ra bất đồng bộ sau đó.

Chọn `details` nội tuyến hoặc `details_cid` kèm `details_nonce` để lưu ngoài chain. Request có cả `details` và `details_cid` trả HTTP 422, kể cả khi `details` là object rỗng. Chỉ ký các trường thuộc cách lưu đã chọn.

### 4. Gửi proof lên Main Chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/supply_chain/submit-proof
```

Phản hồi:

Ví dụ phản hồi này giả định chain có hai block; hậu tố của proof ID là độ dài chain.

```json
{
  "success": true,
  "message": "Proof submitted from 'supply_chain' to main chain",
  "proof_id": "supply_chain_2"
}
```

### 5. Lấy thông tin khối (Chi tiết)

**Endpoint**: `GET /api/ledger/chains/{chain_name}/blocks/{index_or_hash}`

Lấy dữ liệu chi tiết của một khối cụ thể bằng Index (số) hoặc Hash (chuỗi).

**Tham số Query**:

* `resolve_cid` (boolean): Nếu `True`, server sẽ giải mã các `details_cid` từ IPFS và trả về dữ liệu gốc trong trường `details`.

**Ví dụ**:
```bash
curl -X GET "http://localhost:2661/api/ledger/chains/supply_chain/blocks/10?resolve_cid=true" \
     -H "X-API-Key: your_api_key"
```

### 6. Truy vết entity trên tất cả chuỗi

```bash
curl -s "http://localhost:2661/api/ledger/entities/PROD-001/trace"
```

Hoặc giới hạn trong một chuỗi:

```bash
curl -s "http://localhost:2661/api/ledger/entities/PROD-001/trace?chain_name=supply_chain"
```

### 6. Lấy thống kê chuỗi

```bash
curl -s http://localhost:2661/api/ledger/chains/supply_chain/stats
```

### 7. Lấy block theo trang

```bash
curl -s "http://localhost:2661/api/ledger/chains/supply_chain/blocks?limit=5&offset=0"
```

## Mã trạng thái & lỗi phổ biến

* 200 OK: Thành công cho GET/POST đa số trường hợp.
* 201 Created: Tạo Sub-Chain thành công.
* 400 Bad Request: `chain_name` không hợp lệ khi tạo (chỉ cho phép `[a-zA-Z0-9_\-]`).
* 403 Forbidden. Bên gọi thiếu quyền với tài nguyên hoặc tổ chức.
* 404 Not Found. Không tìm thấy chain hoặc channel được yêu cầu.
* 422 Unprocessable Entity. Event không qua xác thực request hoặc chữ ký.
* 503 Service Unavailable. Ordering hoặc storage của channel chưa thể tiếp nhận request.
* 500 Internal Server Error: Lỗi xử lý nội bộ (ví dụ lỗi khi liệt kê chuỗi, khi thêm sự kiện, gửi proof, thống kê, truy xuất blocks).

## Ghi chú triển khai (rút gọn từ `hierachain/api/ledger/events.py`)

* DI lười (lazy DI): dùng các singleton nhẹ `get_hierarchy_manager()` và `get_entity_tracer()` cho request lifecycle.
* `POST /api/ledger/chains/{chain_name}/events`: dùng `timestamp` do client cung cấp, nếu không có thì đặt `time.time()`; chuyển `event_id` do client cung cấp thành khóa idempotency của ordering; event nội tuyến không có chữ ký và thiếu `details` dùng `{}`. Request có chữ ký giữ lại các trường gốc để xác minh về sau.
* `POST /api/ledger/chains/{chain_name}/submit-proof`: gọi `HierarchyManager.submit_proof_to_main_chain()`; thành công nghĩa là block proof MainChain đã ký được hoàn tất và kiểm tra lại sau khi đọc từ SQLite, PostgreSQL hoặc `RedisLedgerAdapter`. Thiếu storage hoặc backend chưa hỗ trợ sẽ trả lỗi.
* `GET /api/ledger/chains/{chain_name}/blocks`: khi `Block` không có `to_event_list`, có fallback chuyển đổi từ Arrow Table (`to_pylist`) để an toàn.

## Liên quan

* Kiến trúc tổng quan: [Tổng quan](../architecture/overview.md)
* Hierarchical module: [Hierarchical](../modules/hierarchical.md)
* Core module: [Core](../modules/core.md)

Danh sách block nhận `limit` từ 1 đến 100 (mặc định 10) và `offset >= 0`; giá trị không hợp lệ trả HTTP 422. Giới hạn này áp dụng cho số block, không phải tổng byte của các sự kiện. Xung đột đăng ký sub-chain đồng thời trả HTTP 409.
