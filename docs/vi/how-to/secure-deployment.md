---
title: "Triển khai an toàn"
description: "Bật xác thực, CORS, Rate Limit, API Key và ordering limits; hướng dẫn cấu hình môi trường sản xuất cho HieraChain."
icon: material/shield-check
---

# Triển khai an toàn

Cấu hình xác thực API key, CORS, giới hạn tốc độ và giới hạn ordering trong HieraChain. Kết thúc HTTPS và cấu hình HSTS tại reverse proxy hoặc API gateway doanh nghiệp. Cấp signing identity và bản đồ khóa đáng tin cậy theo [Quickstart](../getting-started/quickstart.md) trước khi khởi tạo chain.

## Chuẩn bị môi trường

* Quản lý secrets bằng biến môi trường/secret manager (không commit .env lên VCS).
* Bật logging phù hợp (`LOG_LEVEL=INFO` hoặc `WARNING`).

## Bật xác thực API key

Trong production, xác thực API key là bắt buộc. `HRC_AUTH_ENABLED=false`, thiếu file key hoặc file key không hợp lệ đều chặn khởi động. Cấu hình:

```dotenv
# .env
HRC_AUTH_ENABLED=true
HRC_API_KEY_LOCATION=header
HRC_API_KEY_NAME=X-API-Key
HRC_API_KEYS_FILE=/absolute/path/to/api-keys.json
HRC_API_KEY_REVOCATIONS_DB=/absolute/path/to/persistent/auth-state.sqlite3
```

Tạo key ban đầu và lưu metadata ở ngoài repository:

```bash
export HRC_API_KEYS_SOURCE_FILE="$HOME/.config/hierachain/api-keys.json"
mkdir -p "$(dirname "$HRC_API_KEYS_SOURCE_FILE")"
hrc key create-api-key --user-id operator --file "$HRC_API_KEYS_SOURCE_FILE" \
  -p chains -p chains:manage -p events -p proofs -p organizations:manage -p channels:manage -p admin
```

Lưu key được in ra vào kho secret của client. Với Docker Compose, đặt `HRC_API_KEYS_SOURCE_FILE` bằng đường dẫn file trên host; Compose mount file chỉ đọc tại `/run/secrets/hrc_api_keys` cho mọi node. Khi chạy trực tiếp, đặt `HRC_API_KEYS_FILE` bằng cùng đường dẫn tuyệt đối. Đặt `HRC_API_KEY_REVOCATIONS_DB` trên vùng lưu trữ ghi được và bền vững mà các worker cùng host dùng chung. Để chia sẻ revocation và lockout giữa các host, đặt cùng `HRC_AUTH_STATE_REDIS_URL` trên mọi node và bật Redis persistence. `hrc key revoke-api-key --user-id <user>` thu hồi mọi key của một user, và các server dùng chung trạng thái đó từ chối key ngay; chạy lệnh với cùng cấu hình revocation của server, ví dụ bên trong container của node. Hiện không có endpoint quản trị để thu hồi key. Server đang chạy tự đọc lại file key khi file thay đổi, nên key tạo bằng `hrc key create-api-key` dùng được từ request kế tiếp. Nếu file sau khi sửa không dùng được, server ghi log lỗi và giữ các key trước đó; để chặn một key, hãy dùng `hrc key revoke-api-key` thay vì xóa trống file. Trên host Linux, Compose vẫn cho container thấy file lúc container khởi động, vì lệnh này thay file mới: hãy khởi động lại các node sau khi tạo key ở đó. Mount cả thư mục thì không bị giới hạn này, nên node chạy bằng `docker/docker-compose.single-writer.yml` không cần khởi động lại.
Profile Compose `stress-test` tùy chọn cũng cần đặt `HRC_API_KEY` bằng một key đã cấp.

Client cần gửi header:

```bash
X-API-Key: <your-secret-key>
```

Mã xác minh API key: `hierachain/security/verify/api_key_verifier.py`. Client WebSocket cũng phải gửi header này.

## Cấu hình CORS

Chỉ cho phép origin tin cậy trong production:

```dotenv
# .env
HRC_CORS_ALLOW_ALL=false
HRC_CORS_ORIGINS=https://admin.example.com,https://console.example.com
```

## Cấu hình HSTS tại proxy HTTPS

Đặt `Strict-Transport-Security` trên response HTTPS tại reverse proxy hoặc API gateway. HieraChain không thêm header này và không cung cấp cấu hình cho nó.

## Bật Rate Limiting

Giảm thiểu DoS ở cấp ứng dụng:

```dotenv
# .env
HRC_RATE_LIMIT=true
HRC_RATE_LIMIT_RPM=100
```

Lưu ý: triển khai thực tế nên kết hợp rate limit ở reverse proxy (Nginx/Envoy/API Gateway).

## Giới hạn ordering

API giới hạn body của request ở 1 MiB (`add_payload_limit` trong `hierachain/api/middleware.py`), còn ordering service nhận tối đa `HRC_EVENT_POOL_MAX_SIZE` event đang chờ cho mỗi Sub-Chain (mặc định 10000). Khi pool đầy, API trả HTTP 503. Hãy kết hợp các giới hạn này với giới hạn tại reverse proxy.

## Khởi động dịch vụ

```bash
python -m hierachain
```

Mặc định phục vụ tại `http://localhost:2661`. Đặt `HRC_API_HOST`/`HRC_API_PORT` nếu cần.

## Kiểm tra

1. Thiếu API key → kỳ vọng 401:

    ```bash
    curl -i http://localhost:2661/api/ledger/chains
    ```

2. Có API key:

    ```bash
    curl -i -H "X-API-Key: <your-secret-key>" http://localhost:2661/api/ledger/chains
    ```

3. Kiểm tra `/api/ledger/ready`; endpoint trả 200 khi database, ổ đĩa, journal, ordering và phục hồi đều ổn:

    ```bash
    curl -i http://localhost:2661/api/ledger/ready
    ```

## Bí mật và cấu hình

* Không ghi secret vào log của dịch vụ hoặc CI. Lệnh cấp key in key ban đầu một lần trên terminal của operator; lưu key vào kho secret của client.
* Dùng `python-dotenv` chỉ trong dev; production dùng hệ thống secrets (K8s Secret, Vault…).
* `hierachain/config/secure_logging.py` che các trường có tên nhạy cảm; nó không nhận ra secret nằm trong văn bản tự do.
* Chỉ cho chủ sở hữu đọc `.env` (mode 0600); production từ chối khởi động khi người khác đọc được file này.

## Danh sách kiểm tra production

Dưới đây là checklist nhanh để triển khai HieraChain trong production:

### Bắt buộc

```bash
# Set production environment
export HRC_ENV=production
# proof_of_federation is also supported; see the PoF page for its extra settings
export HRC_MAINCHAIN_CONSENSUS=proof_of_authority

# Configure PostgreSQL explicitly when using the PostgreSQL storage backend
export HRC_STORAGE_BACKEND=postgres
export DATABASE_URL=postgresql+psycopg://user:password@db:5432/hierachain
# HRC_DATABASE_URL may be used instead of DATABASE_URL

# Enable authentication
export HRC_AUTH_ENABLED=true
export HRC_API_KEYS_FILE=/absolute/path/to/api-keys.json

# Provisioned signing identity and trusted block keys
export HRC_VALIDATOR_IDENTITY=/absolute/path/to/identity.json
export HRC_BLOCK_TRUSTED_KEYS_FILE=/absolute/path/to/trusted-block-keys.json
```

Gán quyền tổ chức cho từng Sub-Chain riêng tư trước khi phục vụ request. Sub-Chain chưa có bản gán dùng resource scope của API key, có thể bao phủ nhiều tổ chức. Xem [quyền truy cập Organization–SubChain](../modules/hierarchical.md).

Với private collection lưu bền vững, cấp `HRC_PRIVATE_COLLECTION_KEY` qua kho bí mật được bảo vệ. Với chia sẻ PoF, đặt `HRC_FEDERATION_CHANNEL` thành channel riêng của bên phát hành trên backend lưu bền vững được hỗ trợ và cấp scope theo [chia sẻ qua PoF](../consensus/pof.md).

### Khuyến nghị

```bash
# Enable rate limiting
export HRC_RATE_LIMIT=true
export HRC_RATE_LIMIT_RPM=100

# HSTS header must be configured at the HTTPS reverse proxy.
```

### Tích hợp doanh nghiệp tùy chọn

HSM, KMS và Vault được tích hợp bên ngoài qua interface `KeyProvider` của ứng dụng; package không đọc biến môi trường Vault.

### Kiểm tra cấu hình

Khi khởi động production, ứng dụng từ chối cấu hình tắt xác thực, thiếu hoặc sai file API key, API key đặt trong query string, CORS mở hoặc dùng wildcard, storage trong bộ nhớ, storage PostgreSQL thiếu URL database, và file identity thiếu hoặc người khác đọc được. MainChain dùng `proof_of_federation` còn cần cấu hình thành viên đầy đủ; xem [PoF giữa các node](../consensus/pof-linking.md). Tên môi trường lạ và các cờ ZK cũ bị từ chối ở mọi môi trường. Cấu hình tích hợp LDAP, HSM và SIEM tại ứng dụng chủ hoặc môi trường triển khai.

## Liên quan

* Mô‑đun Security: [Security](../modules/security.md)
* Kiến trúc Bảo mật: [Bảo mật (chuyên sâu)](../architecture/security.md)
* Tham chiếu Cấu hình: [Config](../reference/config.md)
