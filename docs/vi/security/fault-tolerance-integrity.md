---
title: "Chịu lỗi và toàn vẹn"
description: "Bảo vệ tài nguyên và kiểm tra toàn vẹn thực tế trong HieraChain (không có Resource Guard/Integrity riêng)."
icon: material/shield-check
---

# Chịu lỗi và toàn vẹn

Giới hạn tài nguyên và kiểm tra toàn vẹn ledger chạy tại API middleware, ordering service và block verifier.

## Bảo vệ tài nguyên

* Giới hạn rate và payload nằm trong `hierachain/api/middleware.py` (`add_rate_limit`, `add_payload_limit` với `HRC_RATE_LIMIT`, `HRC_RATE_LIMIT_RPM`, `HRC_RATE_LIMIT_BACKEND`, `HRC_TRUSTED_PROXIES`). Với request POST, PUT và PATCH, middleware kiểm tra `Content-Length` hợp lệ với giới hạn 1 MiB; chỉ đếm byte qua `request.stream()` khi thiếu header này.
* `HRC_EVENT_POOL_MAX_SIZE` mặc định là 10.000 và giới hạn hàng đợi ordering.
* Dùng middleware ứng dụng kết hợp giới hạn tại reverse proxy. Giám sát tài nguyên thuộc về ứng dụng host.

## Kiểm tra toàn vẹn

Việc nạp và xác minh ledger dùng các cơ chế sau:

* Merkle và chain link trong `hierachain/core/block.py` và `core/merkle_tree.py` (tiền tố phân tách domain `0x01`) và `consensus/ordering/storage.py:_verify_chain_links()` (chuỗi `previous_hash`).
* Xác minh proof trong `ProofLedger.verify_proof()` (`hierachain/hierarchical/main_chain/proof_ledger.py`) và `BlockVerifier` (`hierachain/core/block_verifier.py`).
* Cơ chế toàn vẹn runtime dùng chain link, Merkle root, xác minh proof và consensus validation. Snapshot projection có chữ ký chỉ giúp khởi động lại nhanh hơn; block vẫn là nguồn dữ liệu gốc. Khôi phục về trạng thái cũ là việc của người vận hành: xem [Khắc phục thảm họa](../how-to/disaster-recovery.md).
* `BlockVerifier.verify_chain()` kiểm tra chuỗi được truyền vào. Với chuỗi không rỗng, block đầu phải là genesis ở index `0` với `previous_hash` bằng `"0"`, và các liên kết giữa những block đã cung cấp được kiểm tra. Chuỗi rỗng trả `VALID`. API không nhận tip height hoặc hash dự kiến, nên một tiền tố hợp lệ nhưng thiếu các block phía sau vẫn có thể được chấp nhận.

```mermaid
graph LR
    A[Block finalize] --> B[previous_hash check]
    B --> C[Merkle root verify]
    C --> D[Proof verify on MainChain]
    D --> E[Operational recovery if needed]
```

## Liên quan

*   [Journal](../modules/journal.md)
*   [Ghi nhật ký an toàn](./lockdown-logging.md)
