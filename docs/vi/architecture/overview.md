---
title: "Kiến trúc tổng quan"
description: "Tổng quan kiến trúc phân cấp của HieraChain — Main Chain giám sát Sub-Chain, luồng sự kiện, bằng chứng, và các bất biến."
icon: material/eye
---

# Kiến trúc tổng quan

## Mục đích

Main Chain ghi đăng ký Sub-Chain và các lượt gửi proof. Mỗi Sub-Chain giữ event của miền nghiệp vụ và dựng trạng thái hiện tại của entity từ các block đã chốt.

## Kiến trúc & khái niệm

```mermaid
graph BT
    Main[Main Chain - Supervisor]
    subgraph SubChains [Domain Sub-Chains]
        SC_A[Sub-Chain A - Domain A]
        SC_B[Sub-Chain B - Domain B]
        SC_C[Sub-Chain C - Domain C]
    end

    SC_A -->|Submit Proof| Main
    SC_B -->|Submit Proof| Main
    SC_C -->|Submit Proof| Main
```

* Sub-Chain ghi nhận event theo domain, sắp xếp thành block và giữ world state riêng.
* Main Chain ghi hash block và metadata proof dùng để xác minh điểm neo của từng Sub-Chain.
* HierarchyManager lo việc tạo và đăng ký Sub-Chain, gửi proof và các tác vụ đa chuỗi khác.

### Thành phần chính

* `hierachain/hierarchical/main_chain/base.py` xử lý đăng ký và xác thực proof. `hierachain/hierarchical/main_chain/proofs.py` xác minh dữ liệu đọc lại từ lưu trữ và cập nhật chỉ mục proof.
* `hierachain/hierarchical/sub_chain/base.py` là Sub-Chain. Nó ghi nhận event theo domain, sắp xếp thành block, tạo proof và gửi lên Main Chain.
* `hierachain/hierarchical/hierarchy_manager/base.py` là composition root của HierarchyManager. Nó điều phối hệ thống đa chuỗi, quản lý vòng đời Sub-Chain, gửi proof tự động và kiểm tra tính nhất quán liên chuỗi; phần nối storage, vòng đời chuỗi, bootstrap/recovery, trạng thái registry và điều phối liên chuỗi nằm trong các module mixin cùng thư mục `hierarchy_manager/`.
* `hierachain/api/storage/ipfs_client.py` cung cấp lưu trữ IPFS off-chain. Chi tiết nghiệp vụ lớn hoặc nhạy cảm được giữ ngoài chuỗi; event trong sổ cái lưu `details_cid`, `details_nonce`, `details_metadata` tùy chọn và các trường event thông thường.
* `hierachain/consensus/ordering/service.py` là Ordering Service. Nó sắp xếp event trước khi tạo block và được Sub-Chain khởi tạo.

### Luồng tiêu biểu

```mermaid
sequenceDiagram
    participant Event as Event Source
    participant Sub as Sub-Chain
    participant Order as Ordering Service
    participant Main as Main Chain

    Event->>Sub: Record event (add_event)
    Sub->>Order: Order events
    Order-->>Sub: Ordered events
    Sub->>Sub: Package Block (finalize_block)
    Sub->>Main: Submit Proof (submit_proof_to_main)
    Main->>Main: Verify & Store Proof
    Main-->>Sub: Acknowledge
```

1. Ghi event và tạo block trên Sub-Chain. `SubChain.add_event()` nhận event và đưa qua khâu sắp xếp nội bộ. Event được gom thành block và `finalize_block()` chạy khi đủ điều kiện.
2. Gửi proof lên Main Chain. `SubChain.submit_proof_to_main()` dùng hash block mới nhất làm `proof_hash` và đưa Merkle root của các event trong block vào metadata proof. Phương thức xác nhận điểm neo bằng cách đọc lại block có chữ ký của Main Chain từ lưu trữ.
3. Báo cáo toàn cục. `HierarchyManager.get_system_integrity_report()` tổng hợp kết quả xác thực và thống kê của Main Chain cùng các Sub-Chain. `get_main_chain_stats()` trả thống kê của Main Chain.
4. Điều phối hệ thống. `HierarchyManager` xử lý gửi proof định kỳ bằng `configure_auto_proof_submission`, đồng bộ và kiểm tra tính nhất quán liên chuỗi.

## Liên quan

* Bắt đầu nhanh: [Bắt đầu nhanh](../getting-started/quickstart.md)
* Thuật ngữ: [Thuật ngữ](../glossary.md)
* Mô-đun cốt lõi: [Core](../modules/core.md)
