---
title: API Ledger
description: "Tài liệu REST API Ledger của HieraChain: endpoint, schema, ví dụ request/response, và các trường hợp lỗi."
icon: material/numeric-1-circle
---

# API Ledger

## Mục đích

Mô tả các endpoint REST trong phiên bản API Ledger dùng để tương tác với HieraChain: quản lý chuỗi, ghi sự kiện, gửi bằng chứng (proof), truy vết thực thể, thống kê và truy xuất block.

Các ví dụ gửi event bằng `curl` chưa có chữ ký dùng cho môi trường phát triển. Cả hai endpoint gửi event yêu cầu payload có chữ ký trong production. Xem [Ký request gửi event](#signing-event-requests).

## Gửi event kèm chi tiết trên IPFS

Để không ghi payload JSON lớn vào ledger:

1. Gửi nội dung tới `POST /api/ledger/chains/{chain_name}/payloads` dạng `{"details": {...}, "metadata": {...}}`. API mã hóa, lưu lên IPFS và trả `details_cid`, `details_nonce` cùng `details_metadata` với HTTP 201.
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
* GET `/api/ledger/ready`: Readiness của database, ổ đĩa, journal, ordering và phục hồi; HTTP 503 khi có kiểm tra chưa đạt.
* GET `/api/ledger/chains`: Liệt kê Main Chain và các Sub-Chain mà bên gọi có quyền đọc.
* POST `/api/ledger/chains/{chain_name}/create`: Tạo Sub-Chain với query parameter tùy chọn `chain_type` (mặc định `generic`). Khi bật xác thực, key cần có `chains` và `chains:manage`. Trả về `201` nếu tạo mới hoặc `200` nếu chain đã tồn tại.
* POST `/api/ledger/chains/{chain_name}/events`: Thêm sự kiện vào Sub-Chain. Yêu cầu quyền `events`; `user_id` từ API key đã xác thực trở thành `submitted_by`, cặp `sender`/`signature` nếu có được xác minh trên payload canonical của request. Production từ chối event không ký bằng HTTP 422.
* POST `/api/ledger/chains/{chain_name}/payloads`: Mã hóa payload JSON và lưu lên IPFS để dùng cho event sau đó. Yêu cầu quyền `events` và quyền ghi trên Sub-Chain. Trả HTTP 503 khi IPFS bị tắt hoặc không khả dụng.
* GET `/api/ledger/chains/{chain_name}/events/status?event_id={event_id}`. Đọc trạng thái ordering của một event trên Sub-Chain. API key cần quyền `chains` và bên gọi cần quyền đọc Sub-Chain.
* POST `/api/ledger/channels/{channel_id}/organizations/{org_id}/events`: Thêm sự kiện vào channel bằng user của API key đã xác thực và role ghi đã đăng ký trong organization.
* GET `/api/ledger/channels/{channel_id}/events/status?event_id={event_id}`. Đọc trạng thái event trên channel. API key cần quyền `chains` và bên gọi cần quyền đọc channel.
* POST `/api/ledger/chains/{chain_name}/submit-proof`: Gửi proof từ Sub-Chain lên Main Chain. Khi MainChain dùng PoF và đang tới lượt node khác, API trả HTTP 202 không kèm `main_chain_block_index`; proof trong hàng đợi sẽ được chốt sau.
* GET `/api/ledger/chains/{chain_name}/stats`: Lấy thống kê chuỗi.
* GET `/api/ledger/chains/{chain_name}/blocks?limit=10&offset=0&resolve_cid=false`: Lấy danh sách block (có phân trang). Nếu `resolve_cid=true`, tự động tải dữ liệu chi tiết từ IPFS.
* GET `/api/ledger/chains/{chain_name}/blocks/{index_or_hash}`: Lấy chi tiết một block cụ thể.
* GET `/api/ledger/entities/{entity_id}/trace[?chain_name=...&resolve_cid=false]`: Truy vết sự kiện trong các Sub-Chain có quyền đọc. Mỗi sự kiện có trường `chain` chỉ chuỗi nguồn, và `chains` liệt kê các Sub-Chain có sự kiện khớp. Nếu `resolve_cid=true`, giải mã chi tiết sự kiện từ IPFS.
* POST `/api/ledger/chains/{chain_name}/entities`: Đăng ký entity trên Sub-Chain (`202`).
* GET `/api/ledger/chains/{chain_name}/entities/{entity_id}`: Đọc trạng thái hiện tại của entity.
* POST `/api/ledger/chains/{chain_name}/entities/{entity_id}/actions`: Gửi thao tác có kiểm tra quy tắc (`202`).
* POST `/api/ledger/cross-chain-operations`: Ghi một thao tác trên hai Sub-Chain qua 2PC (`202`).
* GET `/api/ledger/cross-chain-operations/{operation_id}`: Đọc trạng thái của thao tác liên chuỗi.
* GET `/api/ledger/chains/{chain_name}/organizations`: Liệt kê các tổ chức được gán cho Sub-Chain. Route này và hai route tiếp theo cần key đã xác thực có `chains` và `chains:manage`.
* PUT `/api/ledger/chains/{chain_name}/organizations/{org_id}`: Gán tổ chức với `{"permissions": ["read", "write", "proofs"]}` (một hoặc nhiều quyền). Lần gán đầu tiên giới hạn Sub-Chain cho các tổ chức được gán.
* DELETE `/api/ledger/chains/{chain_name}/organizations/{org_id}`: Xóa một lần gán.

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

## Trạng thái event và xác nhận proof {#event-status-and-proof-receipts}

Phản hồi trạng thái Sub-Chain gồm `chain_name`, `event_id` và `status`. `pending`, `processing` và `certified` là các bước trước khi block được lưu bền vững. `ordered` xác nhận event nằm trong block đã lưu. Endpoint trả `rejected` khi quyết định từ chối đã được ghi bền vững.

Phản hồi trạng thái channel gồm `channel_id`, `event_id` và `status`. `pending` nghĩa là channel đã tiếp nhận event và đang chờ chốt block. `ordered` nghĩa là event nằm trong block đã chốt. Với lưu trữ channel bền vững, block đó đã được ký và ghi vào kho lưu trữ.

Cả hai endpoint trạng thái trả HTTP 404 nếu không tìm thấy event. Nếu quá trình khôi phục hoặc lưu trữ khiến trạng thái chưa thể xác định, API có thể trả HTTP 503.

Khi gửi proof thành công, phản hồi gồm hash của block Sub-Chain được neo (`proof_hash`), chỉ số block Main Chain ghi proof (`main_chain_block_index`) và chỉ số block Sub-Chain được neo (`sub_chain_block_index`). Nếu proof neo bị xung đột, endpoint trả HTTP 409.

## Schema chính (trích từ `hierachain/api/ledger/schemas.py`)

* `EventRequest`

    * `entity_id: str`
    * `event_type: str`
    * `event_id: str | None` (Khóa idempotency do client cung cấp; gửi lại nội dung không đổi để tái sử dụng)
    * `timestamp: float | None` (Thời gian event do client cung cấp; gửi lại giá trị gốc khi retry kèm `event_id`)
    * `details: dict[str, object] | None` (On-chain data)
    * `details_cid: str | None` (Off-chain CID reference)
    * `details_nonce: str | None` (24 ký tự hex, bắt buộc khi có `details_cid`)
    * `details_metadata: dict[str, object] | None`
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
    * `proof_hash: str | None`
    * `main_chain_block_index: int | None`
    * `sub_chain_block_index: int | None`

* `EntityTraceResponse`

    * `entity_id: str`
    * `chains: list[str]`
    * `events: list[dict[str, object]]`

* `ChainStatsResponse`

    * `chain_name: str`
    * `total_blocks: int`
    * `total_events: int`
    * `proof_count: int | None`
    * `registered_sub_chains: int | None`

## Thao tác trên entity {#entity-operations}

Các endpoint này kiểm tra trạng thái entity và quy tắc domain trước khi đưa event vào hàng đợi. Thao tác ghi cần scope `events` và quyền ghi trên Sub-Chain; thao tác đọc cần `chains` và quyền đọc. Sub-Chain do phiên bản cũ lưu mà không hỗ trợ entity trả về `409`.

| `action` | Trường |
| --- | --- |
| `start_operation` | `operation_type` |
| `complete_operation` | `operation_type`; thao tác phải đang chạy |
| `allocate_resource` | `resource_type`, `resource_id`, `allocation_type` (`assigned`, `reserved`, `released`, `transferred`), `target_entity_id` |
| `quality_check` | `check_type`, `check_result` (`passed`, `failed`, `pending`) |
| `update_status` | `status`, `reason` |
| `approve` | `approval_type`, `approval_status` (`approved`, `rejected`, `pending`) |

Mọi action đều nhận thêm `details`. Người kiểm tra hoặc phê duyệt là user đã xác thực. `202` nghĩa là event đã nằm trong journal ordering; trạng thái entity thay đổi khi block được commit.

## Thao tác liên chuỗi {#cross-chain-operations}

Entity phải được đăng ký trên cả hai chain và bên gọi cần quyền ghi trên cả hai. Hãy tự chọn `operation_id` (UUID) để request gửi lại trả về thao tác đầu tiên thay vì tạo thao tác mới; cùng ID với nội dung khác trả về `409`. `state` là `committed`, `rolled_back`, `failed`, hoặc `in_doubt` trong lúc hai chain xác nhận block. Gọi lại endpoint GET đến khi trạng thái không còn là `in_doubt`. Xem [2PC liên chuỗi](../workflows/cross-chain-2pc.md).

```bash
curl -s -X POST http://localhost:2661/api/ledger/chains/production/entities \
  -H 'X-API-Key: '"$HRC_API_KEY" -H 'Content-Type: application/json' \
  -d '{"entity_id": "PROD-001", "data": {"product": "sample"}}'

curl -s -X POST http://localhost:2661/api/ledger/chains/production/entities/PROD-001/actions \
  -H 'X-API-Key: '"$HRC_API_KEY" -H 'Content-Type: application/json' \
  -d '{"action": "start_operation", "operation_type": "assembly", "details": {"line": "A1"}}'

curl -s -X POST http://localhost:2661/api/ledger/cross-chain-operations \
  -H 'X-API-Key: '"$HRC_API_KEY" -H 'Content-Type: application/json' \
  -d '{"operation_id": "5f1c2a34-6b7d-4e8f-9a0b-1c2d3e4f5a6b", "source_chain": "production", "destination_chain": "storage", "entity_id": "PROD-001", "operation_type": "transfer", "details": {"quantity": 5}}'
```

Ở production, các thao tác ghi này phải được ký bằng khóa có trong `HRC_BLOCK_TRUSTED_KEYS_FILE`. Ký byte canonical của các trường đã gửi, gồm `sender` và bỏ `signature`, cộng với định danh trên đường dẫn: `chain_name` khi đăng ký, `chain_name` và `entity_id` với action, không thêm gì với thao tác liên chuỗi. Định danh trên đường dẫn chỉ gửi trong URL. Ledger lưu nội dung đã ký cùng event.

## Ký request gửi event {#signing-event-requests}

Truyền `KeyPair` Ed25519 của ứng dụng để tạo request. Ký body đã qua xác thực schema, gồm `sender` và bỏ trường `signature`. Gửi kết quả bằng API key có quyền ghi tương ứng.

```python
from time import time
from uuid import uuid4

from hierachain.api.ledger.schemas import EventRequest
from hierachain.core.cryptographic import KeyPair
from hierachain.security.verify.signature_verifier import SignatureVerifier


def build_signed_event(signing_key: KeyPair) -> dict[str, object]:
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

Ví dụ này neo block `1` của Sub-Chain vào block `5` trên Main Chain. Main Chain gán proof ID theo số thứ tự proof của chuỗi chính.

```json
{
  "success": true,
  "message": "Proof submitted from 'supply_chain' to main chain",
  "proof_id": "PROOF-2",
  "proof_hash": "4f4bb59f98bfce90b00534973d9186742cafc746a39e12ef15ed52dff03d67d6",
  "main_chain_block_index": 5,
  "sub_chain_block_index": 1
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

### 7. Lấy thống kê chuỗi

```bash
curl -s http://localhost:2661/api/ledger/chains/supply_chain/stats
```

### 8. Lấy block theo trang

```bash
curl -s "http://localhost:2661/api/ledger/chains/supply_chain/blocks?limit=5&offset=0"
```

## Mã trạng thái & lỗi phổ biến

* 200 OK: Thành công cho GET/POST đa số trường hợp.
* 201 Created: Tạo Sub-Chain thành công.
* 202 Accepted: Đã nhận thao tác trên entity hoặc liên chuỗi; block được commit sau.
* 400 Bad Request: `chain_name` không hợp lệ khi tạo (chỉ cho phép `[a-zA-Z0-9_\-]`).
* 403 Forbidden. Bên gọi thiếu quyền với tài nguyên hoặc tổ chức.
* 404 Not Found. Không tìm thấy chain, channel hoặc event được yêu cầu.
* 409 Conflict. ID event được dùng lại với nội dung khác, hoặc proof đã lưu xung đột với block mới nhất được yêu cầu của Sub-Chain. Cũng trả về khi thao tác không phù hợp với trạng thái entity hoặc quy tắc domain.
* 422 Unprocessable Entity. Event không qua xác thực request hoặc chữ ký.
* 503 Service Unavailable. Ordering hoặc storage của channel chưa thể tiếp nhận request.
* 500 Internal Server Error: Lỗi xử lý nội bộ (ví dụ lỗi khi liệt kê chuỗi, khi thêm sự kiện, gửi proof, thống kê, truy xuất blocks).

## Ghi chú triển khai (rút gọn từ `hierachain/api/ledger/events.py`)

* DI lười (lazy DI): dùng các singleton nhẹ `get_hierarchy_manager()` và `get_entity_tracer()` cho request lifecycle.
* `POST /api/ledger/chains/{chain_name}/events`: dùng `timestamp` do client cung cấp, nếu không có thì đặt `time.time()`; chuyển `event_id` do client cung cấp thành khóa idempotency của ordering; event nội tuyến không có chữ ký và thiếu `details` dùng `{}`. Request có chữ ký giữ lại các trường gốc để xác minh về sau.
* `POST /api/ledger/chains/{chain_name}/submit-proof`: gọi `HierarchyManager.submit_proof_to_main_chain()`; thành công nghĩa là block proof MainChain đã ký được hoàn tất và kiểm tra lại sau khi đọc từ SQLite, PostgreSQL hoặc `RedisLedgerAdapter`. Thiếu storage hoặc backend chưa hỗ trợ sẽ trả lỗi.
* `GET /api/ledger/chains/{chain_name}/blocks`: dùng `Block.to_event_list()` để trả các payload event độc lập. Tùy chọn phân giải CID chỉ áp dụng cho dữ liệu phản hồi.

## Liên quan

* Kiến trúc tổng quan: [Tổng quan](../architecture/overview.md)
* Hierarchical module: [Hierarchical](../modules/hierarchical.md)
* Core module: [Core](../modules/core.md)

Danh sách block nhận `limit` từ 1 đến 100 (mặc định 10) và `offset >= 0`; giá trị không hợp lệ trả HTTP 422. Giới hạn này áp dụng cho số block, không phải tổng byte của các sự kiện. Xung đột đăng ký sub-chain đồng thời trả HTTP 409.
