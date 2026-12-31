---
title: "Neo giữ Bằng chứng"
description: "Neo giữ các bằng chứng mã hóa từ chuỗi con lên chuỗi chính để đảm bảo tính bất biến toàn cục."
icon: material/anchor
---

# Neo giữ bằng chứng

## Tổng quan

Khi gửi proof, Main Chain neo block đã chốt gần nhất của Sub-Chain theo hash của block. Main Chain ghi hash và metadata của điểm neo, gồm Merkle root của event. Event nghiệp vụ nằm trên Sub-Chain. Lệnh gửi thành công sau khi block MainChain có chữ ký hoàn tất và được xác minh lúc đọc lại từ SQLite, PostgreSQL hoặc `RedisLedgerAdapter`. Khi khởi động, hệ thống xác minh chuỗi đã lưu và lập checkpoint. Các lần gửi sau xác minh block tại checkpoint, phần chuỗi mới nối và anchor được yêu cầu nếu anchor cũ hơn checkpoint. SQLite dùng WAL với `synchronous=FULL` cho các lần commit này. Storage thiếu hoặc không hỗ trợ sẽ làm lệnh thất bại.

Luồng tự động chạy sau khi block Sub-Chain hoàn tất, khi đã hết khoảng thời gian cấu hình và có block mới chưa được gửi. Endpoint REST có xác thực cũng có thể kích hoạt gửi proof.

---

## Biểu đồ luồng

```mermaid
sequenceDiagram
    autonumber
    participant SC as 📦 SubChain
    participant MC as 🔗 MainChain

    SC->>SC: auto_submit_proof_if_needed()
    SC->>SC: Check: chain length > 1 AND block finalized

    SC->>SC: summary_metadata()
    SC->>MC: add_proof(sub_chain_name, proof_hash, metadata)
    MC-->>SC: Proof queued
    SC->>MC: Finalize signed proof block, save and read back from storage
    MC-->>SC: Durable proof confirmed

    SC->>SC: Record proof_submitted event
    SC->>SC: Update last_proof_submission timestamp
```

---

## Các bước chi tiết

| Bước | Mô tả |
|:-----|:------|
| **1. Kiểm tra kích hoạt** | `auto_submit_proof_if_needed()` trả về ngay nếu chưa bật gửi tự động, sau đó kiểm tra thời gian đã trôi qua và có block mới đã hoàn tất. |
| **2. Metadata proof** | `summary_metadata()` tạo metadata tóm tắt; MainChain từ chối trường chi tiết bị cấm trong dict hoặc list lồng nhau và lọc đệ quy các container được chấp nhận trước khi ghi. |
| **3. Ghi lên Main Chain** | `MainChain.add_proof()` xác thực rồi đưa proof vào hàng chờ; đường submit hoàn tất và đọc lại block đã ký từ storage bền vững. |
| **4. Ghi nhận** | Chỉ sau khi đọc lại thành công, Sub-Chain ghi event `proof_submitted` với ID tất định `proof-submitted:<chain>:<index>:<hash>` và timestamp của block, rồi cập nhật `last_proof_submission`. Ghi nhận lại cùng proof tái sử dụng event đó thay vì lỗi kiểm tra nội dung stable-ID. |

---

## Cấu hình

| Cài đặt | Mặc định | Mô tả |
|:--------|:---------|:------|
| `HRC_AUTO_PROOF_SUBMISSION` | `true` | Tự gửi proof đến hạn |
| `HRC_PROOF_SUBMISSION_INTERVAL` | `60` | Số giây tối thiểu giữa hai lần gửi tự động |

Gửi tự động mặc định bật cho các chain do `HierarchyManager` quản lý và cần storage ledger bền vững. Đặt `HRC_AUTO_PROOF_SUBMISSION=false` hoặc gọi `HierarchyManager.configure_auto_proof_submission(False)` để tắt. `SubChain` dùng độc lập giữ `auto_proof_submission=False` đến khi manager hoặc bên gọi đặt lại. Proof vẫn có thể gửi tường minh qua endpoint proof hoặc `hrc chain submit-proof`.

---

## Xử lý lỗi

| Tình huống | Hành vi |
|:-----------|:--------|
| Ghi lên Main Chain lỗi | Ghi log exception, không cập nhật `last_proof_submission`; thử lại ở khối tiếp theo |
| MainChain dùng PoF và đang tới lượt node khác | Proof nằm trong hàng đợi và được chốt ở lượt của node này; endpoint trả HTTP 202 |
| Thiếu storage bền vững, backend chưa hỗ trợ hoặc đọc lại lỗi | Lệnh trả `False`; retry có thể lưu proof đã chờ hoặc đã hoàn tất mà không ghi bản trùng. |

---

## Lớp và phương thức chính

| Bước | Lớp / Phương thức | Tệp |
|:-----|:--------------|:-----|
| Kích hoạt | `SubChain.auto_submit_proof_if_needed()` | `hierarchical/sub_chain/anchoring.py` |
| Metadata proof | `summary_metadata()` | `hierarchical/sub_chain/proof_payload.py` |
| Neo lên Main | `MainChain.add_proof()` | `hierarchical/main_chain/base.py` |

---

## Liên quan

- [Gửi Sự kiện](./event-submission.md): luồng kích hoạt quy trình này
- [Xác thực Tính toàn vẹn](./integrity-validation.md): kiểm tra nhất quán proof giữa Sub-Chain và Main Chain
