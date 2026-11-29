---
title: "Đồng thuận & Sắp xếp (Consensus & Ordering)"
description: "Hoàn tất block PoA, xác minh PoF cũ và ordering cục bộ trong HieraChain."
icon: material/sync
---

# Đồng thuận và sắp thứ tự

## Mục đích

Phần này mô tả cơ chế consensus và Ordering Service mà HieraChain dùng để giữ block và event được sắp xếp, toàn vẹn và có thể xác minh.

## Kiến trúc & khái niệm

* Đồng thuận cơ sở: `hierachain/consensus/base_consensus.py` định nghĩa giao diện block dùng cho PoA và bộ xác minh PoF cũ.
* Proof of Authority (PoA): `hierachain/consensus/proof_of_authority.py` xử lý đồng thuận trong một organization, một MainChain quản lý các Sub-Chain nội bộ.
* Đồng thuận block PoF cũ: `hierachain/consensus/proof_of_federation.py` xác minh leader theo lịch và chữ ký trên block trước bước hoàn tất. [Chia sẻ PoF](../consensus/pof.md) dùng channel riêng của bên phát hành và các Sub-Chain PoA.
* Ordering Service: `hierachain/consensus/ordering/` sắp xếp event trước khi tạo block và gồm nhiều thành phần (Processor, Certifier, BlockBuilder).

### Luồng điển hình

```mermaid
sequenceDiagram
    participant SC as Sub-Chain
    participant OS as Ordering Service
    participant C as PoA Finalizer
    participant MC as Main Chain

    SC->>OS: 1. Submit Event
    OS->>OS: Queue & Batch
    OS->>OS: 2. Build block and assign index/link
    OS->>C: Finalize block
    C-->>OS: Finalized block
    OS->>OS: Sign header, persist and enqueue
    SC->>OS: get_next_block()
    OS-->>SC: Persisted block
    SC->>SC: 3. Validate/add unchanged block and update state
    SC->>MC: 4. Submit proof (Sub-Chain block hash)
    MC-->>SC: Acknowledge
```

1. Sub-Chain nhận event và đẩy vào hàng đợi của Ordering Service.
2. Ordering Service gom sự kiện theo ngưỡng kích thước và thời gian, tạo block, gọi bộ hoàn tất đồng thuận đã cấu hình, ký header và lưu block trước khi đưa vào hàng đợi.
3. Consumer của Sub-Chain xác minh và áp dụng block đã lưu với index, hash và chữ ký gốc. Production dùng PoA.
4. Khi bật neo bằng chứng lên Main Chain, Sub-Chain gửi bằng chứng chứa hash của block mới nhất để Main Chain ghi nhận.

## Cấu hình

Các biến trong `hierachain/config/settings.py`:

* `HRC_MAINCHAIN_CONSENSUS` chọn đồng thuận MainChain và dùng `HRC_CONSENSUS_TYPE` khi chưa đặt biến chính. Mặc định là `proof_of_authority`. Môi trường phát triển và kiểm thử cũng hỗ trợ selector cũ `proof_of_federation`.
* `HRC_BLOCK_INTERVAL` đặt giãn cách bổ sung cho block PoA. Cơ chế block cũ có cấu hình riêng trên instance.

Ví dụ môi trường:

```dotenv
HRC_CONSENSUS_TYPE=proof_of_authority
HRC_ZK_REQUIRED_MAINCHAIN=false
```

## Tính năng & hạn chế

* PoA tin cậy các authority đã đăng ký. Throughput phụ thuộc vào gom lô, đồng bộ journal và storage.
* Xác minh PoF cũ yêu cầu danh sách validator và khóa công khai khớp nhau. Luồng block thông thường xác minh chữ ký leader. Kiểm tra quorum là helper riêng.
* Ordering giữ thứ tự event và việc gom batch ổn định trước khi đóng block.

## Liên quan

* Kiến trúc tổng quan: [Tổng quan](overview.md)
* Hierarchical module: [Hierarchical](../modules/hierarchical.md)
* Data Models: [Data Models](../reference/data-models.md)
* Config: [Config](../reference/config.md)
