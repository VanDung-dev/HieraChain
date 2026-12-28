---
title: "Bản đồ mã nguồn"
description: "Ánh xạ Khái niệm - Mã nguồn giúp AI và Developer nhanh chóng định vị tệp mã."
icon: material/map
---

# Bản đồ mã nguồn

Tài liệu này ánh xạ các khái niệm trong tài liệu kỹ thuật tới các tệp mã nguồn cụ thể. Giúp AI và Developer nhanh chóng định vị vị trí code dựa trên ngữ cảnh.

## Kiến trúc cốt lõi (core architecture)

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Blockchain (Base) | `hierachain/core/blockchain.py` | Lớp cơ sở quản lý chuỗi, thêm khối, kiểm tra tính toàn vẹn. |
| Block Structure | `hierachain/core/block.py` | Event của block (Arrow), Merkle root, hash header chuẩn hóa và chữ ký. |
| Block Hash Contract | `hierachain/core/block_contract.py` | Header block chuẩn hóa và hash SHA-256 (hợp đồng v1). |
| Hợp đồng event và proof | `hierachain/core/event_contract.py`, `hierachain/core/proof_contract.py` | Định danh và xác thực event dùng chung, ID xác nhận proof và kiểm tra phạm vi bao phủ của proof neo. |
| Phân trang event | `hierachain/core/event_query.py` | Đọc event đã chốt theo thứ tự ledger, qua chỉ mục hoặc bộ lọc Arrow. |
| World State | `hierachain/state/world_state.py` | Chiếu trạng thái entity từ block đã chốt và trả snapshot độc lập. |
| Main Chain | `hierachain/hierarchical/main_chain/base.py`, `hierachain/hierarchical/main_chain/proofs.py` | Ghi đăng ký Sub-Chain và lượt gửi proof, lập chỉ mục biên nhận proof đã xác minh. |
| Sub Chain | `hierachain/hierarchical/sub_chain/base.py` | Chuỗi con (Layer 2), xử lý dữ liệu Domain và tạo Proof. |
| Hierarchy Manager | `hierachain/hierarchical/hierarchy_manager/base.py` | Composition root của coordinator, ủy quyền cho các module trong `hierarchy_manager/`. |
| Đối chiếu sổ cái | `hierachain/hierarchical/hierarchy_manager/reconciliation.py` | Định kỳ neo sang nhân chứng bên ngoài và so sánh block đã lưu, proof trên MainChain và proof ở nhân chứng. |
| Báo cáo toàn vẹn | `hierachain/hierarchical/hierarchy_manager/system_ops.py`, `hierachain/hierarchical/hierarchy_manager/validation.py` | Lập báo cáo hệ thống và liên chuỗi, gồm tính nhất quán của proof neo và trạng thái chờ proof. |

## Consensus & Ordering

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Ordering Service | `hierachain/consensus/ordering/service.py` | Nhận Event, sắp xếp thứ tự trước khi tạo Block. |
| Block Builder | `hierachain/consensus/ordering/block_builder.py` | Xây dựng khối từ các event đã sắp xếp. |
| Block Manager | `hierachain/consensus/ordering/block_manager.py` | Quản lý vòng đời khối trong hệ thống ordering. |
| Khôi phục ordering | `hierachain/consensus/ordering/recovery.py`, `hierachain/consensus/ordering/idempotency.py` | Phát lại journal bền vững và đối chiếu nội dung event với bản ghi đã chốt hoặc đang chờ. |
| Proof of Authority | `hierachain/consensus/proof_of_authority.py` | Cơ chế đồng thuận PoA (Intra-Organization). |
| Lớp liên kết PoF | `hierachain/consensus/proof_of_federation.py` | Lớp endorsement của leader luân phiên trên các node PoA và bộ xác minh của nó; selector `proof_of_federation` theo từng chain còn là thử nghiệm và bị từ chối ở production. Xem [Lớp liên kết PoF trên PoA](../consensus/pof-linking.md). |
| Chia sẻ PoF | `hierachain/hierarchical/federation.py`, `hierachain/hierarchical/federation_records.py` | Bên phát hành kiểm soát chia sẻ trên PoA qua publication, grant, revocation, decision và receipt có chữ ký. |

## API and interfaces

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| API Server | `hierachain/api/server.py` | Điểm khởi chạy server FastAPI. |
| API Ledger | `hierachain/api/ledger/router.py`, `hierachain/api/ledger/schemas.py` | Tiếp nhận và đọc trạng thái event, đọc block, truy vết entity và trả biên nhận proof. |
| API Business | `hierachain/api/business/router.py` | Quản lý tổ chức, thành viên, channel và private collection. |
| Federation API | `hierachain/api/business/federation.py` | Endpoint cho bên phát hành và bên nhận trong vòng đời chia sẻ PoF. |
| API Admin | `hierachain/api/admin/` | Trạng thái node, gửi event bảo mật và xác minh danh tính. |
| WebSocket Manager | `hierachain/api/websocket/manager.py` | Quản lý kết nối WebSocket real-time. |
| IPFS Client | `hierachain/api/storage/ipfs_client.py` | Tích hợp lưu trữ off-chain (AES-256-GCM). |
| API server entry | `hierachain/__main__.py` | `python -m hierachain` khởi chạy API; `hrc` điều phối lệnh CLI. |
| SDK client | `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py` | Truy cập ledger đồng bộ và bất đồng bộ, gồm cấp phép từ bên phát hành cho bản sao federation. |
| Kiểu dữ liệu SDK | `hierachain/sdk/types.py` | Định nghĩa cấu hình client và giải mã JSON thành kết quả có kiểu. |

## Security and identity

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| ZK Prover | `hierachain/security/zk_prover.py` | Mock phát triển; backend production chưa triển khai. |
| Key Manager | `hierachain/security/key_manager.py` | Quản lý API key, quyền và thu hồi. |
| Key Provider | `hierachain/security/key_provider.py` | Cung cấp khóa cho Node. |
| Block Verifier | `hierachain/security/verify/block_verifier.py` | Kiểm tra tính toàn vẹn của Block. |
| Signature Verifier | `hierachain/security/verify/signature_verifier.py` | Kiểm tra chữ ký số. |

## Storage and persistence

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Hợp đồng lưu trữ | `hierachain/adapters/database/contract.py`, `hierachain/adapters/database/sql_types.py`, `hierachain/adapters/database/redis_types.py` | Thao tác của adapter, kiểu dữ liệu lưu trữ và khả năng của driver. |
| Adapter SQL | `hierachain/adapters/database/sqlite_adapter.py`, `hierachain/adapters/database/postgres_adapter.py` | Lưu trữ bền vững chuỗi, block, snapshot registry và bản ghi channel. |
| Adapter Redis | `hierachain/adapters/database/redis_adapter.py`, `hierachain/adapters/database/redis_ledger.py` | Lập chỉ mục phụ trợ và lưu Redis ledger append-only riêng với kiểm tra độ bền lưu trữ. |

## Network and cluster

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Network Client | `hierachain/network/network_client.py` | Giao tiếp & Trao đổi dữ liệu giữa các Node. |
| ZMQ Transport | `hierachain/network/zmq_transport.py` | Giao thức nhắn tin qua ZeroMQ. |
| Đồng bộ liên cấp | `hierachain/cluster/cross_level_sync.py`, `hierachain/cluster/cross_level_sync_types.py` | Cursor đồng bộ, proof neo bền vững trên Main Chain, trạng thái và kiểu kết quả. |

## CLI and configuration

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| CLI Commands | `hierachain/cli/` | Các lệnh admin do `hierachain/cli/__init__.py` điều phối, gồm `key`. |
| Configuration | `hierachain/config/settings.py` | Quản lý biến môi trường và cấu hình hệ thống. |
| Logging Config | `hierachain/config/logging.py` | Cấu hình hệ thống logging tập trung. |

## Advanced modules

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Error Mitigation | `hierachain/journal/` | Ghi nhật ký bền vững (EventJournal). |
| Domains | `hierachain/domains/` | Logic nghiệp vụ theo miền (chains, events, utils). |
| JSON chuẩn hóa | `hierachain/serialization.py` | Kiểu giá trị JSON, kiểm tra số hữu hạn và biểu diễn byte ổn định để tính digest. |
| Versioning | `hierachain/config/version.py` | Quản lý phiên bản và semantic versioning. |
