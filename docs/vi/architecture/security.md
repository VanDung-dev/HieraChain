---
title: "Kiến trúc bảo mật"
description: "Tổng quan cơ chế bảo mật ở cấp kiến trúc: xác thực API key, khóa, làm sạch input, logging và rate limit."
icon: material/shield-lock
---

# Kiến trúc bảo mật

Trang này mô tả các cơ chế bảo mật và cách chúng được sử dụng trong kiến trúc HieraChain. Phạm vi của từng kiểm tra phụ thuộc vào luồng thực thi và cách caller tích hợp.

## Các trụ cột bảo mật chính

Phòng thủ được chia thành năm nhóm phối hợp với nhau:

* Authorization và kiểm soát truy cập:

    * `hierachain/security/verify/api_key_verifier.py` xử lý xác thực API key.
    * Scope quản lý channel và organization được thực thi tại route handler tương ứng.

* Logging và tính toàn vẹn:

    * `hierachain/config/secure_logging.py` ghi log JSON có cấu trúc và che các trường nhạy cảm theo tên; nó không có cơ chế xác minh log bị sửa.

* Fault tolerance và tính toàn vẹn:

    * `hierachain/core/block_verifier.py` kiểm tra hash, liên kết và chữ ký tin cậy của block khi ledger nạp và commit.
    * `hierachain/journal/` giữ bền vững các event đã tiếp nhận, còn `hierachain/hierarchical/hierarchy_manager/recovery.py` khôi phục và xác minh lịch sử đã lưu khi khởi động.

* Làm sạch input:

    * `hierachain/security/sanitization.py` giúp ngăn injection bằng cách trung hòa HTML/template và áp allowlist cho tên file.

* Encryption và khóa:

    * `hierachain/core/identity_loader.py` nạp node identity và các khóa block tin cậy.
    * `hierachain/security/key_provider.py` chứa các provider khóa Ed25519, gồm `FileVaultProvider` (Fernet/PBKDF2, chỉ dùng cho development).
    * `hierachain/security/key_manager.py` quản lý vòng đời API key và thu hồi.

Xác thực, CORS và giới hạn tốc độ được cấu hình trong `hierachain/config/settings.py`. HieraChain không thêm header HSTS và không làm mutual TLS; hãy cấu hình TLS và HSTS tại reverse proxy HTTPS.

## Tích hợp vào hệ thống

* API Server (`hierachain/api/server.py`) dùng payload/rate-limit middleware, `CORSMiddleware` và `APIKeyVerifier` khi bật xác thực. Không có middleware kiểm tra CPU/RAM trên mọi request.
* Xác thực API key và scope áp dụng tại HTTP handler. Lời gọi Python trực tiếp cần caller tin cậy và không tự đi qua middleware HTTP.
* Logging an toàn: `hierachain/config/secure_logging.py` và `hierachain/security/sanitization.py` giúp giảm rò rỉ dữ liệu nhạy cảm.

## Cấu hình liên quan (trích)

Các biến trong `settings.py` (đều dùng tiền tố `HRC_*`):

* `HRC_AUTH_ENABLED`, `HRC_API_KEY_LOCATION`, `HRC_API_KEY_NAME`
* `HRC_CORS_ALLOW_ALL`, `HRC_CORS_ORIGINS`
* `HRC_RATE_LIMIT`, `HRC_RATE_LIMIT_RPM`, `HRC_RATE_LIMIT_BACKEND`, `HRC_TRUSTED_PROXIES`

## Luồng tiêu biểu

```mermaid
sequenceDiagram
    participant Client
    participant API as FastAPI
    participant Auth as APIKeyVerifier
    participant Handler as Route handler
    Client->>API: Request
    API->>API: Payload/rate limits and CORS
    API->>Auth: Verify API key when authentication enabled
    Auth-->>API: Verified user or rejection
    API->>Handler: Route permission checks
    Handler-->>Client: Result or error
```

1. Giới hạn payload/rate và xác thực API key chạy ở API; kiểm tra scope/role phụ thuộc route. Rate-limit Redis lỗi trả 503 cho request không được miễn.
2. Block có chữ ký được kiểm tra bằng trusted key.

## Liên quan

* Mô‑đun Security: [Security](../modules/security.md)
* Tham chiếu Config: [Config](../reference/config.md)
* API Ledger: [API Ledger](../reference/api-ledger.md)
