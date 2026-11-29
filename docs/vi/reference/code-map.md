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
| Main Chain | `hierachain/hierarchical/main_chain/base.py` | Chuỗi chính (Layer 1), chỉ lưu Proof và quản lý Sub-chain. |
| Sub Chain | `hierachain/hierarchical/sub_chain/base.py` | Chuỗi con (Layer 2), xử lý dữ liệu Domain và tạo Proof. |
| Hierarchy Manager | `hierachain/hierarchical/hierarchy_manager/base.py` | Composition root của coordinator, ủy quyền cho các module trong `hierarchy_manager/`. |

## Consensus & Ordering

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Ordering Service | `hierachain/consensus/ordering/service.py` | Nhận Event, sắp xếp thứ tự trước khi tạo Block. |
| Block Builder | `hierachain/consensus/ordering/block_builder.py` | Xây dựng khối từ các event đã sắp xếp. |
| Block Manager | `hierachain/consensus/ordering/block_manager.py` | Quản lý vòng đời khối trong hệ thống ordering. |
| Proof of Authority | `hierachain/consensus/proof_of_authority.py` | Cơ chế đồng thuận PoA (Intra-Organization). |
| Bộ chọn PoF cũ | `hierachain/consensus/proof_of_federation.py` | Chọn block MainChain cục bộ trong development và test. |
| Chia sẻ PoF | `hierachain/hierarchical/federation.py`, `hierachain/hierarchical/federation_records.py` | Bên phát hành kiểm soát chia sẻ trên PoA qua publication, grant, revocation, decision và receipt có chữ ký. |

## API and interfaces

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| API Server | `hierachain/api/server.py` | Điểm khởi chạy server FastAPI. |
| API Ledger | `hierachain/api/ledger/router.py` | API cơ bản (Blocks, Chain info). |
| API Business | `hierachain/api/business/router.py` | Quản lý tổ chức, thành viên, channel và private collection. |
| Federation API | `hierachain/api/business/federation.py` | Endpoint cho bên phát hành và bên nhận trong vòng đời chia sẻ PoF. |
| API Admin | `hierachain/api/admin/` | API hệ thống (Admin, Health). |
| WebSocket Manager | `hierachain/api/websocket/manager.py` | Quản lý kết nối WebSocket real-time. |
| IPFS Client | `hierachain/api/storage/ipfs_client.py` | Tích hợp lưu trữ off-chain (AES-256-GCM). |
| API server entry | `hierachain/__main__.py` | `python -m hierachain` khởi chạy API; `hrc` điều phối lệnh CLI. |
| SDK client | `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py` | Truy cập ledger đồng bộ và bất đồng bộ, gồm cấp phép từ bên phát hành cho bản sao federation. |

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
| SQLite Adapter | `hierachain/adapters/database/sqlite_adapter.py` | Lưu trữ database SQLite nhẹ, hiệu năng cao. |
| Redis Adapter | `hierachain/adapters/database/redis_adapter.py` | Key-value store cho caching và consensus state. |

## Network and cluster

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Network Client | `hierachain/network/network_client.py` | Giao tiếp & Trao đổi dữ liệu giữa các Node. |
| ZMQ Transport | `hierachain/network/zmq_transport.py` | Giao thức nhắn tin qua ZeroMQ. |
| Cross-Chain Sync | `hierachain/cluster/cross_level_sync.py` | Cursor đồng bộ và neo proof có chữ ký vào MainChain qua storage bền vững. |

## CLI and configuration

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| CLI Commands | `hierachain/cli/` | Các lệnh admin do `hierachain/cli/__init__.py` điều phối, gồm `key`. |
| Configuration | `hierachain/config/settings.py` | Quản lý biến môi trường và cấu hình hệ thống. |
| Logging Config | `hierachain/config/logging.py` | Cấu hình hệ thống logging tập trung. |

## Advanced modules

| Khái niệm | Đường dẫn File | Vai trò |
|-----------|----------------|---------|
| Error Mitigation | `hierachain/error_mitigation/` | Ghi nhật ký bền vững (EventJournal). |
| Domains | `hierachain/domains/` | Logic nghiệp vụ theo miền (chains, events, utils). |
| Versioning | `hierachain/config/version.py` | Quản lý phiên bản và semantic versioning. |
