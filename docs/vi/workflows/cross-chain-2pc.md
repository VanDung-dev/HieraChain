---
title: "Giao dịch Liên chuỗi (2PC)"
description: "Điều phối Two-Phase Commit bền vững với cơ chế phục hồi theo hướng commit."
icon: material/swap-horizontal
---

# Thao tác Liên chuỗi (2PC)

## Tổng quan

Coordinator chuẩn bị cả hai participant `DomainChain`, sau đó fsync và đọc lại quyết định COMMIT từ journal riêng trước khi yêu cầu participant commit. Mỗi participant xác nhận sau khi đối chiếu event bắt đầu và event hoàn tất với nội dung trong block đã lưu bền vững của mình. Coordinator fsync và đọc lại bản ghi `committed` cuối cùng rồi mới báo `COMMITTED`. Lệnh khởi tạo trả mã giao dịch ngay cả khi orderer vẫn đang xử lý event. Sau khi quyết định COMMIT đã bền vững, quá trình phục hồi tiếp tục theo hướng commit.

Trước khi COMMIT bền vững, coordinator yêu cầu cả hai participant abort. Coordinator chỉ báo `ROLLED_BACK` sau khi cả hai xác nhận và bản ghi rollback cuối cùng đã được đọc lại từ journal. Nếu thiếu xác nhận của một bên hoặc chưa xác nhận được lần ghi journal, giao dịch giữ `IN_DOUBT` và coordinator thử lại rollback.

Khi khởi động, chain được lưu dưới dạng domain chain và chain có tên trong bản ghi coordinator chưa hoàn tất được khôi phục thành participant `DomainChain`. Các chain đã lưu khác vẫn là `SubChain` chung với lịch sử đã ký và event đang chờ nguyên vẹn. Đăng ký chỉ thực hiện một lần: `register_chain(name, kind, ...)` và `create_sub_chain()` từ chối tên đã đăng ký thay vì thay thế chain hiện có, và chain chung đã khôi phục vẫn giữ nguyên loại chung cho đến khi được tạo lại thành chain domain dưới một tên mới.

## Luồng thành công

```mermaid
sequenceDiagram
    autonumber
    participant Client
    participant TM as CrossChainTransactionManager
    participant SRC as Source DomainChain
    participant DST as Destination DomainChain
    participant CJ as Coordinator journal

    Client->>TM: initiate_transaction(src, dst, payload)
    TM->>CJ: fsync and read back begin
    TM->>SRC: prepare_transaction(tx_id, payload, true)
    SRC-->>TM: prepared
    TM->>DST: prepare_transaction(tx_id, payload, false)
    DST-->>TM: prepared
    TM->>CJ: fsync and read back prepared
    TM->>CJ: fsync and read back COMMIT decision
    TM->>SRC: submit or reconcile both events
    TM->>DST: submit or reconcile both events
    TM-->>Client: tx_id
    TM->>SRC: confirm both events in durable blocks
    TM->>DST: confirm both events in durable blocks
    TM->>CJ: fsync and read back committed
    Client->>TM: get_transaction(tx_id)
    TM-->>Client: COMMITTED
```

## Lỗi và phục hồi

```mermaid
flowchart TD
    PENDING --> PREPARED
    PENDING --> ABORTING
    PREPARED --> ABORTING
    ABORTING -->|both abort acks| ROLLED_BACK
    ABORTING -->|an abort is unconfirmed| IN_DOUBT
    IN_DOUBT -->|no durable COMMIT| ABORTING
    PREPARED -->|fsynced COMMIT decision| COMMITTING
    COMMITTING -->|both block confirmations and durable ack| COMMITTED
    COMMITTING -->|an ack is missing| IN_DOUBT
    IN_DOUBT -->|durable COMMIT| COMMITTING
    PENDING --> FAILED
```

| Tình huống | Trạng thái | Phục hồi |
|:-----------|:-----------|:--------|
| Participant không prepare được | Chỉ `ROLLED_BACK` sau khi cả hai xác nhận abort; nếu không thì `IN_DOUBT` | Retry cả hai lệnh abort khi participant khả dụng. |
| Thiếu chain hoặc chain không hỗ trợ 2PC trước prepare | `FAILED` | Đăng ký các participant `DomainChain` cần thiết rồi bắt đầu giao dịch mới. |
| Kết quả ghi quyết định COMMIT chưa xác định | `IN_DOUBT` | Đọc coordinator journal trước khi hành động. COMMIT đã bền vững thì retry commit; nếu không có COMMIT thì retry abort. |
| Commit participant lỗi sau COMMIT bền vững | `IN_DOUBT` | Không rollback. Bản ghi `prepared` bền vững xác nhận cả hai participant đã xác thực payload; khôi phục trạng thái còn thiếu từ payload và marker journal, rồi chỉ retry event còn thiếu. |
| Bước chứng nhận ghi nhận từ chối event của participant sau COMMIT | `IN_DOUBT` | Kiểm tra event bị từ chối và đối chiếu trạng thái sổ cái. Quyết định COMMIT đã lưu tiếp tục có hiệu lực. |
| Tiến trình khởi động lại khi còn bản ghi chưa hoàn tất | `IN_DOUBT` cho tới khi participant khả dụng | Khôi phục các participant đã ghi tên thành `DomainChain` rồi retry. |

## Cam kết và giới hạn

- Coordinator journal được lưu riêng với OrderingService event journal, vì vậy các bản ghi của nó không bị replay như ledger event.
- Khi khởi động lại, các bản ghi `committed` cũ chưa có xác nhận block được kiểm tra lại trong trạng thái `IN_DOUBT`.
- Coordinator chụp bản sao payload khi bắt đầu 2PC. Tra cứu giao dịch trả về bản sao, nên mã gọi có thể đọc hoặc sửa dữ liệu trả về mà không thay đổi các lượt phục hồi.
- Marker event của participant chứa transaction ID và bước thao tác. Khi retry, participant bỏ qua start hoặc completion event đã được chấp nhận, kể cả sau khi khởi động lại.
- `prepare_transaction()` idempotent với payload và `is_source` giống hệt; payload hoặc vai trò khác cho cùng transaction ID bị từ chối. Gọi `commit_transaction()` lặp lại sau khi thành công trả `True` mà không gửi lại cặp start/completion.
- Loại chain được lưu bền vững (`chains.chain_type = 'domain'`). Sau restart, domain chain đã lưu được khôi phục thành `DomainChain`; dòng `sub` legacy chỉ được rebind khi còn quyết định 2PC chưa hoàn tất nhắc tới nó. Điều này ngăn domain chain âm thầm hạ cấp thành `SubChain` thuần.
- Giao dịch đã kết thúc cũ hơn `HRC_2PC_TTL_SECONDS` (mặc định 86400) bị xóa khỏi bộ nhớ coordinator trong `initiate_transaction()` và `retry_pending()`. Giao dịch chưa kết thúc hoặc đang được claim được giữ lại.
- Sau COMMIT bền vững, phục hồi participant dùng payload đã được coordinator xác thực trước đó và marker event đã nhận; không chạy lại xác thực nghiệp vụ dựa trên entity registry chỉ tồn tại trong bộ nhớ.
- `IN_DOUBT` là trạng thái có thể phục hồi, không phải thất bại cuối cùng. Gọi `transaction_manager.retry_pending()` để retry sau lỗi participant trong lúc chạy; khởi động lại và đăng ký participant cũng kích hoạt retry.
- Recovery chiếm quyền xử lý từng giao dịch trong khi luồng coordinator đang hoạt động. Lần gọi `retry_pending()` đồng thời sẽ bỏ qua giao dịch đó và có thể retry sau khi luồng đang chạy nhả quyền. Coordinator cũng từ chối abort sau quyết định COMMIT bền vững hoặc chưa xác định.

## Method chính

| Hành động | Method | File |
|:----------|:-------|:-----|
| Khởi tạo qua REST | `POST /api/ledger/cross-chain-operations` | `hierachain/api/ledger/operations/cross_chain.py` |
| Khởi tạo | `HierarchyManager.initiate_cross_chain_transaction()` | `hierachain/hierarchical/hierarchy_manager/transaction_ops.py` |
| Điều phối và phục hồi | `CrossChainTransactionManager.initiate_transaction()` / `retry_pending()` | `hierachain/hierarchical/transaction_manager.py` |
| Chuẩn bị, commit hoặc abort | `DomainChain.prepare_transaction()` / `commit_transaction()` / `rollback_transaction()` | `hierachain/domains/chains/domain_chain.py` |

## Liên quan

- [Gửi Sự kiện](./event-submission.md): operation event được đưa vào ordering journal của từng chain trước khi block hoàn thiện bất đồng bộ.
- [Giảm thiểu Lỗi](./error-recovery.md): xử lý lỗi cấp hệ thống và phục hồi journal.
