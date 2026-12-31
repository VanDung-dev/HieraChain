---
title: "Mã hóa và khóa"
description: "Khóa ký, API key và kho khóa do operator quản lý."
icon: material/key-chain
---

# Mã hóa và khóa

Lớp bảo mật này quản lý secret của hệ thống. Bao gồm khóa mã hóa, cặp khóa ký và node identity.

## Key manager và key provider

File: `hierachain/security/key_manager.py`, `hierachain/security/key_provider.py`

Đoạn code này tạo và sử dụng cặp khóa:

* Hỗ trợ Ed25519 cho chữ ký số nhanh và an toàn.
* Provider có thể thay thế hỗ trợ nhiều nguồn khóa:

    * `LocalKeyProvider` giữ khóa trong bộ nhớ cục bộ.
    * `FileVaultProvider` giữ dữ liệu mã hóa trên đĩa bằng Fernet, dùng AES-128-CBC với HMAC.

* API key được băm SHA-256 trước khi vào storage hoặc cache (`HashedKeyStorage`, cache và cache permission). `KeyManager.revoke_key()` của API server lưu bền vững API key đã thu hồi qua SQLite hoặc Redis dùng chung đã cấu hình. Khi không truyền revocation store, `KeyManager` dùng `SQLiteRevocationStore` tại `HRC_API_KEY_REVOCATIONS_DB`. Kiểm tra thu hồi không dùng kết quả permission trong cache.

## Node identity

File: `hierachain/core/identity_loader.py`

`load_node_identity()` đọc node identity được cấu hình qua `HRC_VALIDATOR_IDENTITY`. Identity gồm node ID, chuỗi định danh MSP và cặp khóa ký Ed25519, cùng khóa ký block riêng nếu có. Khi nạp, public key ký không khớp private key sẽ bị từ chối; production còn yêu cầu file có mode `0600`. Không có chứng chỉ X.509 và không có mutual TLS; hãy kết thúc TLS ở reverse proxy.

## Sao lưu và khôi phục khóa

File: `hierachain/cli/key.py`, `hierachain/cli/backup.py`, `hierachain/security/key_provider.py` (`FileVaultProvider`)

Các cơ chế hiện có gồm:

* `hrc node backup` sao chép node identity, bản đồ khóa tin cậy, file API key và `.env` cùng dữ liệu của node đã dừng, và ghi hash SHA-256. Bản sao không được mã hóa. Xem [Độ bền dữ liệu và phục hồi sau sự cố](../how-to/disaster-recovery.md).

* Chạy `hrc key generate --output validator_key.json` (CLI) để tạo cặp Ed25519 bằng `Ed25519PrivateKey.generate()` và ghi JSON hex `{private_key, public_key}`. File mới có mode `0600` trên POSIX; lệnh từ chối ghi đè file đã tồn tại. Với `--node-id`, lệnh ghi node identity (`node_id`, `msp_id`, `signing_key`, `signing_public_key`) dùng cho `HRC_VALIDATOR_IDENTITY`. Các lệnh `show` và `verify` kiểm tra được cả hai loại file.
* Vault mã hóa (chỉ cho dev và test) dùng `FileVaultProvider` để mã hóa file vault bằng `PBKDF2HMAC(SHA256, 310_000 iter)` và `Fernet(AES-128-CBC+HMAC)`. Password được truyền vào constructor. Hỗ trợ HSM hoặc KMS ở production cần một `KeyProvider` riêng cho ứng dụng; runtime không có master-key provider dựng sẵn.
* Bản sao lưu không được tự động phân phối, luân chuyển hay dọn dẹp. Hãy tự sao chép file vault và mọi file khóa nằm ngoài đường dẫn đã cấu hình.

## Phạm vi khóa

* Việc ký block nạp node identity đầy đủ qua `HRC_VALIDATOR_IDENTITY`, gồm cặp khóa ký Ed25519. File CLI chỉ chứa `private_key` và `public_key` là file provider, không phải identity đầy đủ này. Sao lưu identity cùng `HRC_BLOCK_TRUSTED_KEYS_FILE`; xem [Sao lưu khóa](../workflows/key-backup.md). Không có master-key provider; ứng dụng từ chối khởi động khi đặt `HRC_MASTER_KEY_FILE`.
* API key được quản lý bởi `KeyManager` (tạo, thu hồi, phân quyền, cache qua `KeyStorage`/`KeyCacheManager`), không phải khóa ký cho từng entity.
* Không có phân cấp sẵn như Master tới Domain tới Entity. Cách ly domain dựa trên việc tách Sub-Chain.

## Liên quan

*   [Authorization & Access Control](./authorization-access-control.md)
