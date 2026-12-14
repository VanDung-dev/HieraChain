---
title: "Cluster Module"
description: "Đồng bộ chéo cấp giữa main chain và các sub-chain."
icon: material/server-network
---

# Cluster Module (`hierachain/cluster/*`)

## Tổng quan

Module **Cluster** chứa runtime đồng bộ chéo cấp dùng để neo proof của Sub-Chain lên MainChain.

---

## Kiến trúc và thành phần chính

<div class="grid cards" markdown>

*   :material-connection:{ .lg .middle } __Cross-Level Sync__

    ---

    __File__: `cross_level_sync.py`

    * Đồng bộ proof giữa Main Chain và các Sub-Chain.
    * Bảo đảm tính toàn vẹn của cây phân cấp doanh nghiệp.

</div>

---

## Cách sử dụng

`HierarchyManager` sở hữu instance `CrossLevelSyncManager` tùy chọn và dùng nó
để đồng bộ metadata proof giữa main chain và các sub-chain.

Việc gửi proof cho một Sub-Chain được tuần tự hóa trên chain đó trong lúc chụp
tip hiện tại, kiểm tra anchor đã tồn tại, ghi event MainChain và xác minh
read-back bền vững. Các request đồng thời cho cùng một tip Sub-Chain vì vậy
dùng lại một proof anchor thay vì thêm bản trùng. Khóa này cục bộ trong một
object Sub-Chain, không phải khóa phân tán giữa các process.

---

## Liên quan

*   [Network](./network.md)
*   [Bảo mật (Security)](./security.md)
*   [Kiến trúc phân cấp](../architecture/hierarchy.md)

## Trạng thái đồng bộ song song

`CrossLevelSyncManager.get_status()` giữ trạng thái đang chạy khi còn bất kỳ sync hoặc xử lý conflict nào trong nhóm tác vụ chồng lấn. Khi nhóm hoàn tất, trạng thái là `failed` nếu có tác vụ thất bại, ngược lại là `complete`. Tác vụ độc lập tiếp theo mở nhóm mới. `get_stats()` trả về `SyncStats`, trong đó có `active_operations`; `reset()` gây `RuntimeError` khi còn công việc. Lỗi callback hoàn tất được ghi log và không đảo ngược proof đã commit.

`SyncResult.to_dict()` trả về `SyncResultSnapshot` gồm trạng thái, bộ đếm, thời gian thực hiện và state root trước và sau khi đồng bộ. Khi gọi `HierarchyManager.cross_level_sync_subchain()`, hãy đọc `success` và `error_message` trước. Khi tắt đồng bộ xuyên cấp, manager chỉ trả về hai trường này.

---

## Neo proof lên main chain từ xa (đa thiết bị)

Khi mỗi thiết bị chạy node riêng và giữ sub-chain của mình ở local, proof có thể neo lên một main chain trung tâm qua HTTP thay vì đường `CrossLevelSyncManager` trong tiến trình:

* Node thiết bị tắt đồng bộ chéo cấp ở local (`HRC_CROSS_LEVEL_SYNC=false`) để proof không neo vào main chain local của nó.
* `chain.submit_proof_to_remote_mainchain(client)` ký một anchor envelope bằng khóa ký block của node thiết bị (kèm block tip đã ký) và gửi tới `POST /internal/mainchain/anchors`. Receipt được lưu bền tại `data/<chain>/remote_anchor_receipt.json`; gửi lại cùng một tip là idempotent.
* Node trung tâm kiểm chứng chữ ký envelope và chữ ký block theo `HRC_BLOCK_TRUSTED_KEYS_FILE`, ràng buộc tên sub-chain với thiết bị đầu tiên neo nó, và từ chối proof xung đột tại cùng block index cũng như index cũ hơn. Dữ liệu sub-chain ở lại trên thiết bị; main chain chỉ lưu anchor proof.
* `GET /internal/mainchain/anchors/{sub_chain}/latest` trả receipt đã neo mới nhất để đối soát.

```python
from hierachain.config.settings import settings
from hierachain.network.remote_anchor import RemoteMainChainClient

client = RemoteMainChainClient(
    settings.REMOTE_MAINCHAIN_URL,
    api_key=settings.REMOTE_MAINCHAIN_API_KEY or None,
)
chain.submit_proof_to_remote_mainchain(client)
```

Cấu hình phía thiết bị dùng `HRC_REMOTE_MAINCHAIN_URL` và `HRC_REMOTE_MAINCHAIN_API_KEY`. Ở node trung tâm, public key ký block của thiết bị phải có trong `HRC_BLOCK_TRUSTED_KEYS_FILE` dưới block-signing key id của nó, và API key của caller cần quyền `proofs` kèm chain-access grant cho tên sub-chain.
