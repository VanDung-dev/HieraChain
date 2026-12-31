---
title: Thuật ngữ (VI/EN)
description: Bảng thuật ngữ dùng trong tài liệu, duy trì nhất quán dịch Việt ↔ Anh.
icon: material/alphabetical
---

# Thuật ngữ

Ghi chú: Khi một thuật ngữ xuất hiện lần đầu trong mỗi trang, cần kèm định nghĩa ngắn gọn và liên kết về đây.

| Thuật ngữ | Tiếng Việt | Mô tả |
|---|---|---|
| Chain | Chuỗi | Chuỗi khối logic gồm các Block; HieraChain có Main Chain và Sub-Chain. |
| Block | Khối | Đơn vị dữ liệu chứa Event; định nghĩa trong `hierachain/core/block.py`. |
| Blockchain | Chuỗi khối | Quản trị chuỗi Block; `hierachain/core/blockchain.py`. |
| Consensus | Đồng thuận | Quy tắc hoàn tất và xác minh block. MainChain dùng PoA hoặc PoF; Sub-Chain dùng PoA. Xem `hierachain/consensus/`. |
| HieraChain | HieraChain | Sổ cái blockchain phân cấp cho nghiệp vụ doanh nghiệp. |
| Node ID | Node ID | Định danh của node HieraChain (`NODE_ID`/`HRC_NODE_ID`). |
| World State | Trạng thái thế giới | Projection trong bộ nhớ của trạng thái entity mới nhất suy ra từ block đã xác minh; `hierachain/hierarchical/world_state.py`. |
| Journal | Nhật ký | Nhật ký event ghi trước khi vào hàng đợi; `hierachain/journal/journal.py`. |
| Rollback | Hoàn tác | Hoàn tác transaction do `hierachain/hierarchical/transaction_manager.py` sở hữu; không có manager rollback trạng thái toàn cục. |
| Recovery | Phục hồi | Phục hồi runtime qua replay journal, validation và quy trình deployment. |
| Ordering | Sắp xếp | Xếp thứ tự Event; `hierachain/consensus/ordering/*`. |
| Remote anchor | Neo proof từ xa | Proof có chữ ký gửi qua HTTPS tới MainChain ở node khác; `hierachain/network/remote_anchor.py`. |
| Proof of Authority | PoA | Đồng thuận trong một tổ chức; `hierachain/consensus/proof_of_authority.py`. |
| Proof of Federation | PoF | [PoF](consensus/pof.md) ghi bản công bố, quyền, lần thu hồi và biên nhận có chữ ký giữa các tổ chức, dùng Sub-Chain PoA làm nguồn. `hierachain/hierarchical/federation.py` quản lý luồng này. [Liên kết PoF](consensus/pof-linking.md) là cơ chế đồng thuận cùng tên của MainChain. |
| API Key | API key | Khóa truy cập API; `hierachain/security/verify/api_key_verifier.py`. |
| API-key brute-force protection | Bảo vệ brute-force API key | Theo dõi lần xác thực API key thất bại theo IP và khóa IP tạm thời; key prefix chỉ dùng để ghi log; `hierachain/security/brute_force_protector.py`. |
| Entity Tracer | Truy vết thực thể | Truy vết sự kiện theo entity; `hierachain/domains/utils/entity_tracer.py`. |
| Channel | Kênh | Kênh riêng tư giữa các tổ chức; `hierachain/hierarchical/channel/channel.py`. |
| Multi‑Organization | Đa tổ chức | Mạng nhiều tổ chức; `hierachain/hierarchical/multi_org.py`. |
| Private Data | Dữ liệu riêng tư | Bộ sưu tập dữ liệu riêng tư; `hierachain/hierarchical/private_data.py`. |
| Ledger | Sổ cái | Chuỗi block chỉ thêm, lưu event nghiệp vụ. |
| Rate Limiting | Rate limit | Giới hạn tần suất yêu cầu; cấu hình trong `hierachain/config/settings.py`. |
| HTTP Strict Transport Security | HSTS | Header HSTS; đặt tại reverse proxy HTTPS. |
| Cross‑Origin Resource Sharing | CORS | CORS; `hierachain/config/settings.py`. |
| Command Line Interface | CLI | CLI công cụ `hrc`; `hierachain/cli/*`. |
| API Ledger | API Ledger | REST API Ledger; `hierachain/api/ledger/*`. |
| API business | API business | REST API business; `hierachain/api/business/*`. |
| API Admin | API Admin | REST API Admin; `hierachain/api/admin/*`. |
| Cross‑level State Sync | Đồng bộ liên tầng | Đồng bộ qua `hierachain/cluster/cross_level_sync.py` + `hierachain/hierarchical/hierarchy_manager/` + cấu hình `HRC_CROSS_LEVEL_SYNC`. |
| Node identity | Danh tính node | Định danh runtime nạp từ `HRC_VALIDATOR_IDENTITY`; xem `hierachain/core/identity_loader.py`. |
