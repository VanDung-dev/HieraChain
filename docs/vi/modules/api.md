---
title: "Module API"
description: "Hệ thống API đa giao thức: REST ledger/business/admin và WebSocket. Tích hợp bảo mật đa lớp và quản lý dữ liệu IPFS."
icon: material/api
---

# Module API (`hierachain/api/*`)

## Tổng quan

Module API xử lý giao tiếp giữa client bên ngoài và lõi HieraChain. Nó chạy trên FastAPI và hỗ trợ REST và WebSocket. Mục tiêu chính là hiệu năng, nên cùng một service có thể phục vụ cả hai giao thức mà không cần triển khai riêng.

### Thành phần cốt lõi

Import helper của API client, như `hierachain.api.storage.ipfs_client`, không tạo ứng dụng server. Các export `app` và `create_app` nạp server khi được yêu cầu; yêu cầu xác thực production vẫn được kiểm tra. Khi lifespan API kết thúc, hierarchy manager được đóng và provider manager/tracer được reset, kể cả khi khởi động thất bại.

* FastAPI server (`server.py`) là điểm khởi chạy. Nó thiết lập middleware, xác thực và router.
* REST API có ba nhóm (ledger, business, admin) cho thao tác lõi, tính năng nghiệp vụ và quản trị hệ thống. Các node còn gọi nhau qua `/internal/pof/*` và `/internal/mainchain/anchors`.
* Gateway WebSocket kiểm tra quyền đọc khi phát dữ liệu cho subscriber. Sub-Chain dùng `broadcast_event()`, còn channel dùng `broadcast_channel_event()`. Server không thông báo khi block được commit.
* Tích hợp IPFS xử lý dữ liệu off-chain với mã hóa AES-256-GCM. Payload lớn nằm ngoài chain, chỉ CID được lưu trên chain.

## Kiến trúc và bảo mật

API dùng middleware theo lớp. Mỗi request đi qua cùng một chuỗi kiểm tra trước khi tới handler.

### Bảo mật HTTP

* HTTP middleware thêm CSP, X-Frame-Options có giá trị DENY và X-Content-Type-Options có giá trị nosniff. Nó không thêm HSTS; hãy cấu hình header này tại reverse proxy HTTPS.
* Middleware payload giới hạn body POST/PUT/PATCH ở 1 MiB. Nó kiểm tra Content-Length nếu được gửi và đọc stream khi thiếu header này.
* CORS kiểm soát origin nào được gọi API. Môi trường production yêu cầu danh sách cho phép cụ thể.

### Rate limiting

Rate limiting đếm request theo địa chỉ IP của client và hỗ trợ hai backend (`HRC_RATE_LIMIT_BACKEND`):

* In-memory cho triển khai đơn node.
* Redis cho cụm cần đồng bộ bộ đếm.

Mặc định chỉ production bật rate limiting; đặt `HRC_RATE_LIMIT=true` cho môi trường khác. Mặc định là 100 request mỗi phút, được cấu hình qua `HRC_RATE_LIMIT_RPM`.

### Xác thực

`APIKeyVerifier` kiểm tra header `X-API-Key` cho HTTP và WebSocket. Production bắt buộc `HRC_AUTH_ENABLED=true` và file key `HRC_API_KEYS_FILE` đã được cấp; dev/test có thể tắt xác thực. Kết nối và đăng ký WebSocket cần `chains` và `events` (hoặc `all`). Trong production, WebSocket từ chối yêu cầu nếu app không có verifier đang bật hoặc verifier không trả auth context.

## Tham chiếu REST API

### ledger: sổ cái cốt lõi

Các endpoint này tương tác trực tiếp với trạng thái sổ cái:

* `GET /api/ledger/health` kiểm tra tiến trình còn phản hồi; `GET /api/ledger/ready` kiểm tra thêm database, ổ đĩa, journal, ordering và phục hồi.
* `GET /api/ledger/chains` liệt kê Main Chain và Sub-Chain.
* `POST /api/ledger/chains/{chain_name}/create` khởi tạo một sub-chain mới và yêu cầu user đã xác thực có quyền `chains:manage`.
* `GET /api/ledger/chains/{chain_name}/stats` lấy số lượng block, event và proof.
* `POST /api/ledger/chains/{chain_name}/events` gửi event. Để giữ payload lớn ngoài chain, trước đó hãy gửi nó tới `POST /api/ledger/chains/{chain_name}/payloads`; API mã hóa, lưu lên IPFS và trả các trường CID để đưa vào event. `event_id` và `timestamp` tùy chọn cho phép retry tái sử dụng khóa idempotency của ordering thay vì thêm bản ghi trùng. Khi cung cấp `details_cid`, bắt buộc có `details_nonce` khác rỗng gồm 24 ký tự hex; bỏ qua hoặc null trả HTTP 422. Khi có chữ ký, API xác minh trên payload canonical của request, giữ `signature_content` và bảo toàn danh tính ký ở `sender`; `submitted_by` là user của API key đã xác thực. Production từ chối event không ký bằng HTTP 422. Chữ ký kiểu cũ bao phủ `details.payload` khi giá trị này là chuỗi; phản hồi tiếp nhận đến trước certification.
* `GET /api/ledger/chains/{chain_name}/events/status?event_id={event_id}` trả `chain_name`, `event_id` và `status`. API yêu cầu scope `chains` và quyền đọc Sub-Chain. `pending`, `processing` và `certified` là các trạng thái trung gian. `ordered` xác nhận block chứa event đã được lưu bền vững. `rejected` cho biết ordering đã từ chối event. API trả HTTP 404 cho event không tìm thấy khi ordering khả dụng, hoặc HTTP 503 khi chưa xác định được trạng thái trong lúc phục hồi hay bảo trì.
* `GET /api/ledger/channels/{channel_id}/events/status?event_id={event_id}` trả `channel_id`, `event_id` và `status`. API yêu cầu scope `chains` và quyền đọc Channel. `pending` là event đang chờ block đã ký. `ordered` là event đã có trong block được lưu. API gửi event vào Channel trả ID kể cả khi yêu cầu không cung cấp ID.
* `POST /api/ledger/chains/{chain_name}/submit-proof` trả `proof_id`, `proof_hash`, `main_chain_block_index` và `sub_chain_block_index` của proof đã lưu bền vững nếu có.
  API trả HTTP 202 khi MainChain dùng PoF đưa proof vào hàng đợi tới lượt của node này, và HTTP 409 khi anchor xung đột trên MainChain ngăn xác nhận tip Sub-Chain đã yêu cầu.
  Sau khi proof đã lưu bền vững trên MainChain, Sub-Chain có thể ghi lại event xác nhận độc lập với biên nhận HTTP.
* `GET /api/ledger/chains/{chain_name}/blocks` liệt kê block có phân trang và tùy chọn giải mã CID.
* `GET /api/ledger/chains/{chain_name}/blocks/{index_or_hash}` lấy thông tin chi tiết một block theo chỉ số hoặc mã băm.
* `GET /api/ledger/entities/{id}/trace` truy vết entity xuyên suốt hệ thống phân cấp chuỗi.

Xem [quy chuẩn ghi và phục hồi ledger](../workflows/ledger-write-contract.md) về định danh theo phạm vi, HTTP 409 khi retry xung đột và xác nhận bền vững.

### business: tính năng doanh nghiệp

Các endpoint này hỗ trợ quy trình nghiệp vụ:

* Channel tạo đường giao tiếp riêng giữa các tổ chức (`POST /api/business/channels`). Private collection được quản lý theo channel (`POST /api/business/channels/{channel_id}/private-collections`), yêu cầu `channels:manage` và ủy quyền cho `Channel.create_private_collection(...)`.
* Tổ chức và thành viên đăng ký qua dịch vụ tổ chức phân cấp (`POST /api/business/organizations`, `POST /api/business/organizations/{org_id}/members`).

### admin: hệ thống và quản trị

Các endpoint này dành cho vận hành node và hệ thống:

* `POST /api/admin/verify-identity` cho phép node ký challenge hex 1–256 ký tự để chứng minh danh tính. Endpoint cần quyền `chains` và `admin`; mỗi IP client được thử 10 lần mỗi phút, tính theo từng tiến trình API nếu không cấu hình kho trạng thái dùng chung.
* `GET /api/admin/status` cần quyền `admin` và trả trạng thái, version, số Sub-Chain đang hoạt động cùng uptime.
* `GET /api/admin/reconciliation` cần quyền `admin` và trả kết quả đối soát dữ liệu ledger gần nhất.
* `POST /api/admin/maintenance/run` cần quyền `chains:manage`, gửi proof đang chờ của mọi Sub-Chain và hoàn tất block MainChain.
* `POST /api/admin/chains/{chain_name}/secure-events` kiểm tra chữ ký canonical đồng bộ rồi ghi journal và đưa event vào hàng đợi. HTTP 200 trả `status="queued"`, ID event từ ordering trong `event_hash` và thời gian phản hồi trong `timestamp`; client đang chờ `committed` cần cập nhật. Response này không xác nhận block đã commit. Ordering và replay journal xác minh lại `signature_content` gốc cùng ràng buộc với các trường được đưa vào block. Khi hàng đợi quá tải, API trả HTTP 503 với `event_id` và `journaled` trong `detail`.
  Khi orderer xác nhận đã dừng trước khi ghi journal, API giải phóng nonce để client gửi lại cùng yêu cầu đã ký. Nếu journal đã ghi hoặc chưa rõ kết quả, API giữ nonce và trả HTTP 409 khi nonce còn hiệu lực được dùng lại.
  Nếu lượt giữ nonce đã hết hạn hoặc bị mất, ledger vẫn đối chiếu cùng yêu cầu đã ký về ID event ban đầu trong Sub-Chain đó. Dùng lại cùng người ký và nonce với nội dung đã ký khác trả HTTP 409. Orderer có thể tìm lại ID secure event từ trước khi nâng cấp trong journal còn lưu.

## WebSocket (truyền dữ liệu thời gian thực)

Kết nối tới `/ws`. Để chọn chuỗi ngay khi kết nối, truyền `chain_name`, ví dụ `/ws?chain_name=supply_chain`.

Khi bật xác thực, gửi header `X-API-Key` trong WebSocket handshake. Kết nối và từng subscription cần cả quyền `chains` và `events`. Sub-Chain áp dụng quyền đọc của chain. Mỗi lần phát event của channel, hệ thống đối chiếu tư cách thành viên và vai trò hiện tại của người dùng đã xác thực với chính sách đọc channel.

### Các loại message chính

* Client tới server
    * `subscribe` đăng ký nhận tin từ một chain cụ thể hoặc theo loại event.
    * `ping` giữ kết nối.
* Server tới client
    * `connected` mở đầu luồng và chứa ID kết nối.
    * `event` đẩy chi tiết event tới subscriber.
    * `subscribed` xác nhận đăng ký thành công.

## Quan sát (observability)

* `X-Request-ID` gắn UUID cho mỗi request để truy vết log.
* `/metrics` luôn được đăng ký và yêu cầu quyền `admin`. Endpoint xuất registry mặc định của `prometheus_client` cộng các gauge nghiệp vụ ledger (ordering active/pending/block count, dung lượng journal và trạng thái poisoned theo chain, đĩa trống, kết nối WebSocket, tổng lỗi xác thực và từ chối rate-limit), cập nhật tại thời điểm scrape. Thiếu `prometheus-client` thì endpoint trả cùng chuỗi series dưới dạng exposition text thuần.

## Hướng dẫn nhanh (curl)

### Ghi event vào chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/my_chain/events \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_secret_key" \
  -d '{
    "entity_id": "ITEM-123",
    "event_type": "quality_check",
    "details": {"status": "passed", "inspector": "AI-Agent"}
  }'
```

### Truy vết entity

```bash
curl "http://localhost:2661/api/ledger/entities/ITEM-123/trace?resolve_cid=true" \
  -H "X-API-Key: your_secret_key"
```

## Liên quan

* [Hierarchical Structure](./hierarchical.md)
* [Storage & IPFS Integration](./storage.md)
* [Security & Identity](../security/encryption-keys.md)


### Mã hóa JSON

Response JSON được tạo trực tiếp và các handler lỗi HTTP dùng `JSONResponse` của FastAPI/Starlette. Response mặc định và response model tiếp tục dùng validation, serialization và schema OpenAPI của FastAPI/Pydantic. Lỗi validation request giữ status `422` và danh sách `detail`. Thông điệp WebSocket dùng JSON chuẩn, mã hóa thành text frame UTF-8.
