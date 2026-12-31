---
title: "API Business"
description: "Tóm tắt endpoint API Business và ví dụ curl — đồng bộ với hierachain/api/business/*."
icon: material/numeric-2-circle
---

# API Business

API Business cung cấp endpoint cho channel, private collection, quản lý tổ chức và chia sẻ federation do bên phát hành kiểm soát.

## Các thành phần Mã nguồn

* Định tuyến/Endpoint: `hierachain/api/business/router.py`
* Lược đồ dữ liệu: `hierachain/api/business/schemas.py`
* Tích hợp Server: `hierachain/api/server.py` (đăng ký Business router)

## Các Endpoint chính

```mermaid
sequenceDiagram
    participant User
    participant API as API business
    participant Channel as Channel

    User->>API: POST /channels
    API->>Channel: Create channel
    API-->>User: Channel ID

    User->>API: POST /channels/{id}/private-collections
    API->>Channel: create_private_collection(...)
    API-->>User: OK

    User->>API: POST /organizations
    API-->>User: Organization ID
```

* `GET  /api/business/health`: kiểm tra trạng thái hoạt động dịch vụ.
* `POST /api/business/channels`: tạo channel. API key cần quyền `chains` và `channels:manage`.
* `GET  /api/business/channels/{channel_id}`: lấy thông tin channel.
* `POST /api/business/channels/{channel_id}/private-collections`: tạo private collection trong channel. Yêu cầu quyền `channels:manage`; request được ủy quyền cho `Channel.create_private_collection(...)` và thành viên collection phải thuộc channel.
* `POST /api/business/organizations`: đăng ký tổ chức. Cần quyền `chains` và `organizations:manage`; user ID đã xác thực từ API key trở thành quản trị viên đầu tiên.
* `POST /api/business/organizations/{org_id}/members`: quản trị viên tổ chức đăng ký member với role `admin` hoặc `member`. Member ID phải trùng user ID trong API key của member đó.
* `GET  /api/business/organizations/{org_id}`: lấy thông tin tổ chức.
* `GET  /api/business/channels/{channel_id}/proposals`: liệt kê các thay đổi channel đang chờ.
* `POST /api/business/channels/{channel_id}/organizations/{org_id}/proposals`: đề xuất thay đổi channel.
* `POST /api/business/channels/{channel_id}/organizations/{org_id}/proposals/{proposal_id}/endorsements`: xác nhận một thay đổi.
* `DELETE /api/business/channels/{channel_id}/organizations/{org_id}/proposals/{proposal_id}`: rút lại một thay đổi.
* `PUT  /api/business/channels/{channel_id}/organizations/{org_id}/private-collections/{collection}/data/{key}`: ghi giá trị riêng tư.
* `POST /api/business/channels/{channel_id}/organizations/{org_id}/private-collections/{collection}/data/{key}/endorsements`: xác nhận giá trị đang chờ.
* `GET  /api/business/channels/{channel_id}/organizations/{org_id}/private-collections/{collection}/data/{key}`: đọc giá trị riêng tư.

## Cấp tài nguyên và quyền

Các endpoint cấp tài nguyên yêu cầu bật xác thực API key. Operator tin cậy gán scope `organizations:manage` và `channels:manage` khi cấp API key; các route này không tạo key. Tạo organization cũng cần scope `chains`, user ID đã xác thực trong key sẽ thành quản trị viên đầu tiên. Đăng ký member cần scope `chains` và caller phải là quản trị viên hiện có của organization. Tạo channel và tạo private collection cần `chains` và `channels:manage`. Khi gửi event, hệ thống dùng user ID đã xác thực cùng role policy của channel.

Registry organization, member và channel được lưu và khôi phục qua SQLite, PostgreSQL hoặc `RedisLedgerAdapter` đã cấu hình. Redis ledger yêu cầu [cấu hình AOF bền dữ liệu](../modules/storage.md#redis-ledger) khi khởi động. Backend in-memory chỉ tồn tại trong process hiện tại. `ca_config` chỉ được giữ làm metadata trong API process và chưa được dùng để xác minh chứng chỉ member. Các method channel và private collection gọi trực tiếp bằng Python nhận organization ID làm endorsement và yêu cầu caller đáng tin cậy; chúng không xác minh chữ ký endorsement.

Channel chốt block khi batch đạt `block_size` (mặc định 500) hoặc event chờ lâu nhất đạt `batch_timeout` tính bằng giây (mặc định 2). Sau khi khởi động lại, bộ đếm tiếp tục từ các event đang chờ trong ledger. Private collection lưu bền vững cần `HRC_PRIVATE_COLLECTION_KEY` để bảo vệ khóa collection bằng secret bên ngoài cơ sở dữ liệu. Xem [Cấu hình](config.md).

```bash
ORG_PROVISIONER_KEY=replace-me
ORG_ADMIN_KEY=replace-me
CHANNEL_PROVISIONER_KEY=replace-me

curl -s -X POST http://localhost:2661/api/business/organizations \
  -H 'X-API-Key: '"$ORG_PROVISIONER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"org_id": "orgA", "ca_config": {}}'

curl -s -X POST http://localhost:2661/api/business/organizations/orgA/members \
  -H 'X-API-Key: '"$ORG_ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"member_id": "userB", "role": "member"}'

curl -s -X POST http://localhost:2661/api/business/channels \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"channel_id": "test_channel", "organizations": ["orgA"], "policy": {"read": "MEMBER", "write": "ADMIN", "endorsement": "MAJORITY"}}'
```

Gửi event cũng cần API key có quyền `events`.

## Thay đổi channel

Mọi route trong mục này và mục sau cần scope `chains` và tư cách thành viên của channel; bên gọi khác nhận `404`. Chỉ quản trị viên của tổ chức được nêu mới có thể đề xuất, xác nhận hoặc rút lại.

| `action` | `parameters` |
| --- | --- |
| `update_policy` | một hoặc nhiều trường `read`, `write`, `endorsement` |
| `suspend` | `reason` (tùy chọn) |
| `resume` | không có |
| `add_organization`, `remove_organization` | `organization_id` |

Tổ chức đề xuất được tính là endorsement đầu tiên. Thay đổi được áp dụng ngay khi đạt chính sách `endorsement` của channel và `status` trong phản hồi thành `applied`; trước đó là `pending`. Endorsement chỉ được tính khi user đó vẫn là quản trị viên, và tổ chức đang bị loại không có quyền biểu quyết về việc loại chính mình. Trường không xác định trả về `422`; đề xuất trùng hoặc không phù hợp với trạng thái channel trả về `409`.

```bash
curl -s -X POST http://localhost:2661/api/business/channels/test_channel/organizations/orgA/proposals \
  -H 'X-API-Key: '"$ORG_ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"action": "suspend", "parameters": {"reason": "audit"}}'
```

## Dữ liệu riêng tư {#private-data}

Ghi và xác nhận theo chính sách ghi của channel, đọc theo chính sách đọc, và tổ chức phải thuộc collection. Giá trị mới nằm trong `pending` đến khi đạt `endorsement_policy` của collection rồi trở thành `committed`; trong lúc đó giá trị đã commit trước vẫn đọc được. Xác nhận bằng `value_hash` lấy từ phản hồi ghi hoặc đọc, nên mỗi tổ chức chỉ duyệt đúng giá trị mình đã thấy. Phản hồi có `Cache-Control: no-store`.

```bash
curl -s -X PUT http://localhost:2661/api/business/channels/test_channel/organizations/orgA/private-collections/sensitive_docs/data/doc-1 \
  -H 'X-API-Key: '"$ORG_ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"value": {"terms": "net-30"}}'

curl -s -X POST http://localhost:2661/api/business/channels/test_channel/organizations/orgB/private-collections/sensitive_docs/data/doc-1/endorsements \
  -H 'X-API-Key: '"$ORG_B_ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"value_hash": "'"$VALUE_HASH"'"}'
```

## Federation API

`hierachain/api/business/federation.py` đăng ký các route dưới `/api/business/federation`. Xem [chia sẻ qua PoF](../consensus/pof.md) để tra bảng endpoint, cấu hình bên phát hành và luồng của bên nhận.

Endpoint ghi publication, grant, revocation và receipt trả về một bản ghi có chữ ký với `record` và `signature`. Endpoint đọc trạng thái grant trả về `status`, `publication`, `grant`, `revocation` và `receipts`. Endpoint cấp phép trả về `decision` có chữ ký cho thao tác và challenge được yêu cầu. Phản hồi thành công và lỗi do route federation xử lý có header `Cache-Control: no-store`.

Route trả về `401` khi thiếu xác thực, `403` khi thiếu quyền hoặc thao tác nằm ngoài grant, `404` khi bản ghi không tồn tại hoặc không được phép truy cập, `409` khi có xung đột vòng đời hoặc bản ghi, và `503` khi trạng thái bên phát hành không khả dụng. Request sai schema trả về `422`.

## Ví dụ lệnh Curl

```bash
# Health
curl -s http://localhost:2661/api/business/health

# Create channel
curl -s -X POST http://localhost:2661/api/business/channels \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY" \
  -d '{"channel_id": "test_channel", "organizations": ["orgA"], "policy": {"read": "MEMBER", "write": "ADMIN", "endorsement": "MAJORITY"}}'

# Get channel
curl -s http://localhost:2661/api/business/channels/test_channel \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY"

# Create private collection for channel
curl -s -X POST \
  http://localhost:2661/api/business/channels/test_channel/private-collections \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY" \
  -d '{"name": "sensitive_docs", "members": ["orgA"], "config": {"block_to_purge": 1000, "endorsement_policy": "MAJORITY"}}'

# Organization
curl -s -X POST http://localhost:2661/api/business/organizations \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: '"$ORG_PROVISIONER_KEY" \
  -d '{"org_id": "orgA", "ca_config": {}}'

# Get organization
curl -s http://localhost:2661/api/business/organizations/orgA \
  -H 'X-API-Key: '"$ORG_PROVISIONER_KEY"
```

Nếu bật xác thực bằng API key (trong môi trường production), hãy thêm header tương ứng với `settings.API_KEY_NAME` (mặc định là `X-API-Key`).

## Bảo mật & Cấu hình

* Xác thực API key qua `security/verify/api_key_verifier.py` (khi `AUTH_ENABLED=true`).
* Khóa, chữ ký và kiểm soát truy cập: [Module Security](../modules/security.md).
* Cấu hình host/port và bảo mật trong `hierachain/config/settings.py`.

## Liên quan

* API Ledger: [API Ledger](api-ledger.md)
* Kiến trúc Bảo mật: [Bảo mật (chuyên sâu)](../architecture/security.md)
* Các mô-đun: [API](../modules/api.md)
