---
title: "Đồng thuận & Sắp xếp (Consensus & Ordering)"
description: "Hoàn tất block PoA, xác minh liên kết PoF và ordering cục bộ trong HieraChain."
icon: material/sync
---

# Đồng thuận và sắp thứ tự

## Mục đích

Phần này mô tả cơ chế consensus và Ordering Service mà HieraChain dùng để giữ block và event được sắp xếp, toàn vẹn và có thể xác minh.

## Kiến trúc & khái niệm

* Đồng thuận cơ sở: `hierachain/consensus/base_consensus.py` định nghĩa giao diện block dùng cho PoA và bộ xác minh liên kết PoF.
* Proof of Authority (PoA): `hierachain/consensus/proof_of_authority.py` là đồng thuận nội bộ của từng node và chain, đảm nhiệm tạo và sắp xếp block cục bộ cùng việc ký của creator theo danh tính authority riêng của node.
* Lớp liên kết PoF trên PoA: `hierachain/consensus/proof_of_federation.py` liên kết các node PoA bằng cách xác minh leader theo lịch và endorsement của leader trên block trước bước hoàn tất, được thêm trên chữ ký creator PoA của block ([Lớp liên kết PoF trên PoA](../consensus/pof-linking.md)). [Chia sẻ PoF](../consensus/pof.md) dùng channel riêng của bên phát hành và các Sub-Chain PoA.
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

* `HRC_MAINCHAIN_CONSENSUS` chọn đồng thuận MainChain và dùng `HRC_CONSENSUS_TYPE` khi chưa đặt biến chính. Mặc định là `proof_of_authority`. Selector `proof_of_federation` theo từng chain cho loại đồng thuận riêng của chain cũng được hỗ trợ, kể cả ở production khi đáp ứng đủ yêu cầu sẵn sàng khởi động ([Lớp liên kết PoF trên PoA](../consensus/pof-linking.md)).
* `HRC_BLOCK_INTERVAL` đặt giãn cách bổ sung cho block PoA. Triển khai liên kết PoF có cấu hình riêng trên instance.

Ví dụ môi trường:

```dotenv
HRC_CONSENSUS_TYPE=proof_of_authority
HRC_ZK_REQUIRED_MAINCHAIN=false
```

## Tính năng & hạn chế

* PoA tin cậy các authority đã đăng ký. Throughput phụ thuộc vào gom lô, đồng bộ journal và storage.
* Xác minh liên kết PoF yêu cầu danh sách validator và khóa công khai khớp nhau tại height của block. Luồng block thông thường xác minh endorsement của leader được thêm trên chữ ký creator PoA; kiểm tra quorum dùng thành viên có hiệu lực tại height đó. Xem [Lớp liên kết PoF trên PoA](../consensus/pof-linking.md).
* Ordering giữ thứ tự event và việc gom batch ổn định trước khi đóng block.

## Liên quan

* Kiến trúc tổng quan: [Tổng quan](overview.md)
* Hierarchical module: [Hierarchical](../modules/hierarchical.md)
* Data Models: [Data Models](../reference/data-models.md)
* Config: [Config](../reference/config.md)
