---
title: Thao tác Liên chuỗi (Cross-Chain Operations)
description: Cách khởi tạo và phục hồi giao dịch Two-Phase Commit (2PC) bền vững.
icon: material/swap-horizontal
---

# Thao tác Liên chuỗi (2PC)

## Mục đích

`CrossChainTransactionManager` điều phối giao dịch giữa hai participant `DomainChain`. Journal thuộc coordinator lưu metadata giao dịch và quyết định commit bền vững, tách biệt với ordering event journal của từng chain.

## Trạng thái giao dịch

- **`PENDING`**: Coordinator đã tạo giao dịch.
- **`PREPARED`**: Cả hai participant đã chấp nhận yêu cầu prepare; chưa có quyết định commit.
- **`IN_DOUBT`**: Coordinator chưa thể xác nhận giao dịch đã hoàn tất. Trước quyết định COMMIT bền vững, coordinator retry abort; sau quyết định đó, coordinator retry commit.
- **`COMMITTED`**: Cả hai participant đã tìm thấy event bắt đầu và hoàn tất của mình trong block bền vững.
- **`ROLLED_BACK`**: Cả hai participant xác nhận abort trước khi có quyết định COMMIT bền vững.
- **`FAILED`**: Giao dịch không thể bắt đầu, ví dụ chain được chỉ định không tồn tại hoặc không hỗ trợ 2PC.

## Luồng giao dịch

1. Coordinator fsync bản ghi `begin` trước khi prepare participant nào.
2. Coordinator prepare source và destination, sau đó fsync bản ghi `prepared`.
3. Coordinator fsync quyết định COMMIT trước khi gọi `commit_transaction()` ở participant nào.
4. Mỗi participant gửi event bắt đầu và hoàn tất có gắn mã giao dịch, rồi chỉ xác nhận sau khi block bền vững chứa cả hai. Trước đó giao dịch ở `IN_DOUBT` và coordinator tiếp tục retry.
5. Sau khi có cả hai xác nhận, coordinator fsync `committed` và đặt trạng thái `COMMITTED`.

Nếu prepare lỗi, coordinator thử abort cả hai participant. Chỉ đặt trạng thái `ROLLED_BACK` khi cả hai trả về `True`; nếu không, giao dịch ở `IN_DOUBT` và sẽ retry abort. Sau quyết định COMMIT bền vững, coordinator không gọi rollback. Commit lỗi giữ trạng thái `IN_DOUBT` và được retry theo hướng commit.

## Khởi tạo thao tác

Client REST dùng [`POST /api/ledger/cross-chain-operations`](../reference/api-ledger.md#cross-chain-operations). Trong Python:

Dùng coordinator của `HierarchyManager` để journal bền vững và trạng thái phục hồi được chia sẻ:

```python
tx_id = hierarchy_manager.initiate_cross_chain_transaction(
    source_chain_name="sub_chain_finance",
    dest_chain_name="sub_chain_logistics",
    payload={
        "entity_id": "PKG-099238",
        "operation_type": "transfer",
        "details": {"quantity": 500},
    },
)

transaction = hierarchy_manager.transaction_manager.get_transaction(tx_id)
```

Entity phải được đăng ký trên cả hai chain và payload thao tác phải vượt qua bước xác thực của cả hai participant.

## Phục hồi giao dịch chưa hoàn tất

Coordinator retry quyết định bền vững khi khởi động lại và khi participant được đăng ký. Để retry sau lỗi trong lúc chạy:

```python
hierarchy_manager.transaction_manager.retry_pending()
```

Sau restart, chain được lưu với loại domain trở lại thành participant `DomainChain`; chain có tên trong bản ghi 2PC chưa hoàn tất cũng vậy. Chain đã đăng ký loại generic vẫn là `SubChain` chung: `create_sub_chain()` trả `False` với tên đã tồn tại thay vì nâng cấp chain, vì vậy hãy tạo participant là chain domain ngay từ đầu.

Sau COMMIT bền vững, bản ghi `prepared` của coordinator xác nhận cả hai participant đã xác thực payload trước quyết định. Quá trình phục hồi khôi phục dữ liệu participant từ payload và bỏ qua operation event đã có marker trong ordering journal, nên không phụ thuộc vào entity registry chỉ lưu trong bộ nhớ.
