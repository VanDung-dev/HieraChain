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

*   [Neo proof từ xa](../workflows/proof-anchoring.md)
*   [Bảo mật (Security)](./security.md)
*   [Kiến trúc phân cấp](../architecture/hierarchy.md)

## Trạng thái đồng bộ song song

`CrossLevelSyncManager.get_status()` giữ trạng thái đang chạy khi còn bất kỳ sync hoặc xử lý conflict nào trong nhóm tác vụ chồng lấn. Khi nhóm hoàn tất, trạng thái là `failed` nếu có tác vụ thất bại, ngược lại là `complete`. Tác vụ độc lập tiếp theo mở nhóm mới. `get_stats()` trả về `SyncStats`, trong đó có `active_operations`; `reset()` gây `RuntimeError` khi còn công việc. Lỗi callback hoàn tất được ghi log và không đảo ngược proof đã commit.

`SyncResult.to_dict()` trả về `SyncResultSnapshot` gồm trạng thái, bộ đếm, thời gian thực hiện và state root trước và sau khi đồng bộ. Hãy đọc `success` và `error_message` trước. `HierarchyManager.submit_proof_to_main_chain(name)` dùng luồng này và trả về giá trị boolean.

---

## Neo proof lên main chain từ xa (đa thiết bị)

Khi mỗi thiết bị chạy node riêng và giữ sub-chain của mình ở local, proof có thể neo lên một main chain trung tâm qua HTTP thay vì đường `CrossLevelSyncManager` trong tiến trình:

* Nếu chỉ muốn neo lên main chain từ xa, node thiết bị tắt đồng bộ chéo cấp ở local (`HRC_CROSS_LEVEL_SYNC=false`) để proof không neo vào main chain local của nó.
* `chain.submit_proof_to_remote_mainchain(client)` ký một anchor envelope bằng khóa ký block của node thiết bị (kèm phần đầu đã ký của block tip) và gửi tới `POST /internal/mainchain/anchors`. Receipt được lưu bền tại `data/<chain>/remote_anchor_receipt.json`; gửi lại cùng một tip là idempotent.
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

### Nhân chứng tự động và đối chiếu

`HierarchyManager` chạy đối chiếu khoảng năm giây sau khi khởi động, rồi lặp lại sau mỗi `HRC_PROOF_SUBMISSION_INTERVAL` giây. Khi đặt `HRC_REMOTE_MAINCHAIN_URL`, MainChain đó là nhân chứng: mỗi lần chạy sẽ neo từng Sub-Chain có event mới sang đó, không ảnh hưởng việc neo ở local. Hãy chạy nhân chứng trên máy mà người vận hành sổ cái không kiểm soát.

Mỗi lần chạy đóng các event đang chờ của MainChain vào một block và thực hiện các phép kiểm tra sau:

* `stored_blocks`: mỗi chain mỗi lần đọc lại, xác minh và so sánh tối đa 200 block đã lưu với sổ cái đang chạy, theo vòng xoay. Vì vậy chỉnh sửa trong một chain dài chỉ được phát hiện khi vòng xoay đi tới block đó.
* `main_chain`: mọi proof trên MainChain local phải khớp block của Sub-Chain tại index tương ứng.
* `witness`: proof mới nhất ở nhân chứng phải khớp block của Sub-Chain tại index tương ứng, và nhân chứng phải còn giữ proof đã ghi trong receipt local.

| Trạng thái | Ý nghĩa |
|:-------|:--------|
| `matched` | Các bản ghi khớp nhau |
| `pending` | Có event chưa được neo, hoặc chưa có gì được lưu |
| `unverified` | Không hoàn tất được phép kiểm tra, ví dụ nhân chứng không truy cập được hoặc từ chối yêu cầu |
| `mismatch` | Các bản ghi không khớp; log lỗi được ghi ở mỗi lần chạy và không gửi thêm proof sang nhân chứng |

`GET /api/admin/reconciliation` trả về kết quả gần nhất; `status` ở cấp ngoài cùng là trạng thái nghiêm trọng nhất. Node không tự dừng khi phát hiện không khớp.

Anchor envelope chứa phần đầu block đã ký (index, thời gian, các hash, bên tạo và chữ ký) cùng metadata tóm tắt: loại domain, số block và số event, tên loại event trong các block gần đây. Envelope không chứa event, entity ID hay chi tiết event, vì vậy đừng đặt dữ liệu mật trong loại domain hoặc tên loại event. Nâng cấp nhân chứng trước các node neo sang đó: nhân chứng phiên bản cũ từ chối envelope chỉ có phần đầu block, và node báo `unverified` cho tới khi nhân chứng được nâng cấp.

Phép kiểm tra tự động chỉ so sánh proof mới nhất ở nhân chứng; để kiểm toán độc lập, hãy so sánh toàn bộ proof trên MainChain của nhân chứng với sổ cái. Khi chuyển sang nhân chứng mới, hãy xóa `data/<chain>/remote_anchor_receipt.json`; nếu không, proof bị thiếu sẽ được báo là không khớp.
