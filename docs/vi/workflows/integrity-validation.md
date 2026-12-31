---
title: "Xác thực Tính toàn vẹn"
description: "Kiểm tra mật mã trên toàn hệ thống để phát hiện các bất thường, lệch mã băm hoặc khối dữ liệu bị can thiệp trái phép."
icon: material/check-decagram
---

# Xác thực tính toàn vẹn hệ thống

## Tổng quan

`HierarchyManager.validate_cross_chain_consistency()` xác minh khối bằng khóa ký tin cậy và so sánh khối cuối của từng Sub-Chain với bằng chứng MainChain mới nhất của nó.

Phương thức kiểm tra tuần tự các chuỗi đã đăng ký. Bên gọi quyết định thời điểm chạy và cách xử lý thất bại. Phương thức không lên lịch khôi phục hay gửi cảnh báo.

Hai phép kiểm tra khác không cần mã ứng dụng. Manager so sánh block đã lưu, proof trên MainChain và nhân chứng bên ngoài theo lịch, và `GET /api/admin/reconciliation` trả về kết quả gần nhất; xem [Nhân chứng tự động và đối chiếu](../modules/cluster.md). `hrc verify chain` kiểm tra ngoại tuyến một ledger đã lưu.

## Biểu đồ luồng

```mermaid
flowchart TD
    Caller[Operator or application] --> Consistency[validate_cross_chain_consistency]
    Consistency --> Verify[BlockVerifier with trusted keys, sequentially]
    Verify --> Proofs[Compare current tips with latest MainChain proofs]
    Proofs --> Report[Block and proof consistency report]
    Report --> Handle[Caller handles results]
```

## Báo cáo nhất quán liên chuỗi

`validate_cross_chain_consistency()` trả về báo cáo `CrossChainConsistency` gồm `timestamp`, `main_chain_valid`, `overall_consistent`, `sub_chain_validation`, `block_verification` và `proof_consistency`. Việc xác minh khối dùng `BlockVerifier.verify_chain(chain.chain, chain.trusted_public_keys)` cho MainChain và từng Sub-Chain đã đăng ký.

Mỗi bản ghi `ProofConsistency` chứa `consistent`, `tip_anchored`, `pending`, `reason`, `chain_height` và `last_block_index`. Khi có proof, bản ghi còn có `latest_proof_hash`, `latest_block_hash` và `latest_proof_block_index`. `tip_anchored` kiểm tra hash có khớp chính xác với block cuối hiện tại hay không. `consistent` cũng chấp nhận một điểm neo khớp với block trước đó nếu các block tiếp theo chỉ chứa xác nhận proof và metadata đồng thuận.

`pending=True` giải thích trường hợp neo bị thiếu hoặc cũ khi chưa đến lần gửi tiếp theo theo lịch bằng chứng của chuỗi. Nó vẫn đặt `consistent=False` và khiến `overall_consistent=False`. Bản thân độ trễ theo lịch không phải bằng chứng dữ liệu bị sửa trái phép.

```python
# manager is the application's configured HierarchyManager.
consistency = manager.validate_cross_chain_consistency()

for chain_name, proof in consistency["proof_consistency"].items():
    if not proof["consistent"]:
        print(chain_name, proof["pending"], proof["reason"])
```

## Trách nhiệm của bên gọi

Chủ động kết nối việc xử lý báo cáo với hệ thống giám sát hoặc quy trình khôi phục vận hành của ứng dụng. Không có hook tích hợp sẵn từ báo cáo sang cảnh báo hoặc dựng lại chuỗi.

## Lớp và phương thức chính

| Thao tác | Phương thức | Tệp |
|:----------|:-------|:-----|
| Phương thức công khai | `HierarchyManager.validate_cross_chain_consistency()` | `hierachain/hierarchical/hierarchy_manager/system_ops.py` |
| Triển khai kiểm tra nhất quán | `_validate_cross_chain_consistency()` | `hierachain/hierarchical/hierarchy_manager/validation.py` |
| Xác minh chữ ký/hash | `BlockVerifier.verify_chain()` | `hierachain/core/block_verifier.py` |

## Liên quan

- [Neo bằng chứng](./proof-anchoring.md): tạo các neo đã lưu
- [Khôi phục chuỗi](./chain-rehydration.md): đồng bộ chuỗi theo lời gọi rõ ràng
