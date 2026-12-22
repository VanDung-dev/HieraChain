---
title: "Thêm/Tùy biến Consensus"
description: "Cấu hình PoA hoặc thêm cơ chế đồng thuận block qua BaseConsensus."
icon: material/cog-sync
---

# Thêm/Tùy biến Consensus

Dùng hướng dẫn này để cấu hình PoA hoặc tích hợp cơ chế đồng thuận block qua `BaseConsensus`. [Luồng chia sẻ PoF](../consensus/pof.md) chạy trên PoA.

## Cấu hình PoA

1. Đặt đồng thuận MainChain là PoA. Selector MainChain được ưu tiên hơn `HRC_CONSENSUS_TYPE`.

    ```dotenv
    # .env (example)
    HRC_MAINCHAIN_CONSENSUS=proof_of_authority
    HRC_ZK_REQUIRED_MAINCHAIN=false
    ```

Sub-Chain mặc định dùng PoA. PoF cũng có thể được chọn làm loại đồng thuận riêng của chain qua `config={"consensus_type": "proof_of_federation"}`, kể cả ở production khi đáp ứng đủ yêu cầu sẵn sàng khởi động. Xem [Lớp liên kết PoF trên PoA](../consensus/pof-linking.md).

2. Khởi động API server và xác minh luồng cơ bản hoạt động:

    ```bash
    python -m hierachain
    ```

3. Cấp danh tính ký, khóa tin cậy và API key cần thiết theo [Khởi động nhanh](../getting-started/quickstart.md). Ví dụ dưới đây giả định đã tắt xác thực trong dev/test. Gửi sự kiện, rồi đọc khối để xác nhận đã ghi trước khi gửi bằng chứng:

    ```bash
    curl -s -X POST http://localhost:2661/api/ledger/chains/supply_chain/create
    curl -s -X POST http://localhost:2661/api/ledger/chains/supply_chain/events \
      -H 'Content-Type: application/json' \
      -d '{"entity_id":"PROD-001","event_type":"production_complete","details":{"quantity":100}}'
    curl -s http://localhost:2661/api/ledger/chains/supply_chain/blocks
    ```

Sau khi sự kiện xuất hiện trong khối đã lưu, gửi bằng chứng:

```bash
curl -s -X POST http://localhost:2661/api/ledger/chains/supply_chain/submit-proof
```

## Thêm triển khai đồng thuận

1. Xem chuẩn giao diện và triển khai hiện có:

    * Base: `hierachain/consensus/base_consensus.py`
    * PoA: `hierachain/consensus/proof_of_authority.py`
    * Lớp liên kết PoF: `hierachain/consensus/proof_of_federation.py`

2. Tạo lớp mới kế thừa `BaseConsensus` (ví dụ):

    ```python
    from hierachain.consensus.base_consensus import BaseConsensus
    from hierachain.core.block import Block

    class MyConsensus(BaseConsensus):
        def validate_block(self, block: Block, previous_block: Block) -> bool:
            raise NotImplementedError("Implement trusted validation")

        def finalize_block(self, block: Block, authority_id: str | None = None) -> Block:
            raise NotImplementedError("Implement signed finalization")

        def can_create_block(self, authority_id: str | None = None) -> bool:
            raise NotImplementedError("Implement proposer authorization")
    ```

3. Wiring điểm khởi tạo (factory/điểm tích hợp):

    * Cập nhật điểm khởi tạo chain và `validate_ledger_runtime()` để đăng ký selector mới và xác định môi trường được hỗ trợ.
    * Nếu có factory, bổ sung case ánh xạ `my_consensus` → `MyConsensus`.

4. Kiểm thử các phương thức đã triển khai `can_create_block()`, `finalize_block()` và `validate_block()`, bao gồm chữ ký sai và bên đề xuất không có quyền. Sau đó kiểm tra tích hợp API: gửi sự kiện, chờ khối Sub-Chain được lưu, rồi gửi bằng chứng. Giao diện cơ sở không có phương thức `propose` hay `commit`.

Các phương thức trừu tượng trong ví dụ trên cố ý chưa được triển khai và không thể hoàn tất khối hợp lệ. Chỉ định nghĩa lớp không cài nó vào MainChain, SubChain hay API.

## Liên quan

* Kiến trúc/Đồng thuận: [Consensus & Ordering](../architecture/consensus.md)
* Mô‑đun Hierarchical: [Hierarchical](../modules/hierarchical.md)
* Tham chiếu Config: [Config](../reference/config.md)
* API Ledger: [API Ledger](../reference/api-ledger.md)
