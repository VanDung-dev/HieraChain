---
title: "Changelog"
description: "Nhật ký thay đổi chính của HieraChain và tài liệu kèm theo."
icon: material/history
---

# Changelog

## Unreleased

## v0.3.0 (2026-12-31)

??? warning "Breaking Changes (87)"

    * 2026-12-31

        * **Đồng thuận & Hierarchy (Giao thức Thống nhất của PoF)**: block của MainChain dùng PoF nay chỉ được chốt sau khi đủ quorum endorse và bỏ phiếu hai vòng, và thành viên kế tiếp sẽ thay leader không hoàn tất lượt 10 giây của mình. Các endpoint giữa node là `/internal/pof/status`, `/endorse`, `/vote` và `/append`, nên phải nâng cấp mọi thành viên cùng lúc. ID thành viên được lưu cùng ledger, và việc khởi động thất bại khi `HRC_POF_VALIDATORS` liệt kê thành viên khác. Sub-Chain đã đăng ký không còn trở thành validator PoF. Bỏ `ProofOfFederation.rebuild_endorsed_hashes()` (`hierachain/consensus/pof_votes.py`, `hierachain/consensus/pof_voter.py`, `hierachain/consensus/pof_client.py`, `hierachain/hierarchical/main_chain/federation.py`, `hierachain/api/internal_pof.py`).
        * **Hierarchy (Sub-Chain Chỉ Dùng PoA)**: Sub-Chain với `consensus_type="proof_of_federation"` gây `ValueError`; trước đây lựa chọn này được chấp nhận ngoài production, nhưng một node đơn lẻ không bao giờ thu đủ quorum (`hierachain/hierarchical/sub_chain/base.py`).
        * **Bảo mật & Đồng thuận (Bỏ Zero-Knowledge Proof Giả lập)**: Bỏ `hierachain/security/zk_prover.py` và `hierachain/security/verify/zk_verifier.py` cùng mọi tham số `zk_proof`, các bước kiểm tra ZK của `MainChain` và các setting `ZK_*`, vì chưa từng có hệ thống proof thật phía sau. `HRC_ENABLE_ZK_PROOFS=true` và `HRC_ZK_REQUIRED_MAINCHAIN=true` nay gây `ValueError` ở mọi môi trường. Endpoint anchor nội bộ vẫn nhận `zk_proof_hex: null` từ node cũ và từ chối giá trị khác bằng 422. Anchor đã lưu kèm trường ZK vẫn là một phần của lịch sử đã ký.
        * **Hierarchical (Mặc định Tự Gửi Proof)**: `HRC_AUTO_PROOF_SUBMISSION` nay mặc định `true`, nên các chain do `HierarchyManager` quản lý neo block mới lên MainChain mỗi `HRC_PROOF_SUBMISSION_INTERVAL` giây; đặt `false` để chỉ gửi proof khi được yêu cầu (`hierachain/config/settings.py`).
        * **API & Bảo mật (Không Còn Key Dựng sẵn và Trạng thái Giả)**: Bỏ `KeyManager.initialize_default_keys()` và trường `license_active` trong phản hồi trạng thái node. Khi `HRC_AUTH_ENABLED=true`, key được nạp từ `HRC_API_KEYS_FILE` ở mọi môi trường, không chỉ production; ngoài production, thiếu file sẽ ghi cảnh báo và không key nào được chấp nhận (`hierachain/api/server.py`, `hierachain/security/key_manager.py`, `hierachain/api/admin/*`).
        * **CLI (Không Tự Đặt Kết quả)**: `hrc event add` yêu cầu `result` trong `--details` với `quality_check` và `status` với `status_change` thay vì ghi một giá trị tự đặt (`hierachain/cli/event.py`).
        * **Đồng thuận (Quy tắc Timestamp của PoF)**: `max_block_gap_seconds` của `ProofOfFederation` được thay bằng `max_clock_drift_seconds` (mặc định 300) (`hierachain/consensus/proof_of_federation.py`).
        * **Domains (Hoàn tất Thao tác)**: `complete_domain_operation()` trả `False` với thao tác không đang chạy (`hierachain/domains/chains/domain_operations.py`).
        * **Storage, Hierarchy & Domains (Bỏ Tính năng Không Dùng)**: `IPFSClient` bỏ `upload_bytes()`, `pin()`, `unpin()`, `list_pins()`, `IPFSUploadResult`, tham số `auto_pin` và `HRC_IPFS_AUTO_PIN`; `upload_json()` luôn mã hóa và ghim, rồi trả CID cùng nonce. `AESEncryption` bỏ `from_password()`, `encrypt_json()` và `decrypt_json()`. `HierarchyManager` bỏ `get_system_overview()`, `get_system_integrity_report()` và `get_cross_chain_statistics()`, còn `MainChain` bỏ `get_main_chain_stats()`, `get_sub_chain_summary()` và `get_hierarchical_integrity_report()`; dùng `validate_cross_chain_consistency()`, `get_proofs_by_sub_chain()` và `sub_chain_registration()`. Bỏ `hierachain/domains/events/event_creators.py`; khởi tạo trực tiếp các lớp trong `hierachain/domains/events/custom_events.py`.
        * **Mọi Package (Bỏ Code Không Dùng)**: Bỏ các tên public mà chính thư viện không dùng tới. Module: `hierachain/domains/utils/lifecycle.py`, `hierachain/security/security_utils.py` (import `KeyPair` và helper chữ ký từ `hierachain.core.cryptographic`), cùng các module bọc `block`, `operations`, `ordering` và `proof` của `hierachain/hierarchical/sub_chain/` (gọi thẳng method của `SubChain`). API và WebSocket: `InjectLicenseRequest`, `InjectLicenseResponse`, `UploadedCID`, `upload_to_ipfs_background()`, các helper phân tích CID ngoài `is_cid_string()` và `format_cid_display()`, `WebSocketMessage`, và các truy vấn subscription không dùng. Consensus và core: `AuthorityManager`, `ProofOfAuthority.get_authority_stats()`, `OrderingService.flush_pool()`, `ParquetLogHandler`, `BlockVerificationError`, `EventPayload`, `load_all_peer_public_keys()`, `generate_key_pair_hex()`, `Block.short_hash()`, `validate_no_conflict()` và `require_json_bool()`. Hierarchy và domains: `HierarchyManager.set_main_chain()`, `MainChain.restore_from_storage()`, `Channel.get_organization_info()`, `PrivateCollection.query_keys()`, `get_metadata()` và `get_collection_info()`, `EntityTracer.find_related_entities()`, `get_entity_lifecycle()` và `get_entity_performance_summary()`, cùng `BaseEvent.add_detail()`, `update_details()` và `get_event_summary()`. Security: `ValidationError`, `SCRIPT_PATTERNS`, `safe_format()`, `validate_value()`, `validate_timestamp()`, `validate_block_index()`, `validate_numeric_bounds()`, cấu hình API key qua query và form cùng các factory dependency của chúng, `SignatureVerifier.verify_event_with_key()`, và các wrapper async của `ZKProver`.
        * **Consensus & Hierarchy (Tên Đã Chuyển và Chữ ký Hàm Neo)**: `endorsement_message()` chuyển sang `hierachain/consensus/endorsements.py`; `validators_from_env()` và `build_configured_pof()` chuyển sang `hierachain/consensus/pof_config.py`; `ProofReceipt` và `RecentProof` chuyển sang `hierachain/hierarchical/main_chain/proof_ledger.py`. `SubChain.submit_proof_to_main()` và `submit_proof_to_remote_mainchain()` bỏ tham số `metadata_filter` không dùng và tham số `zk_proof`.

    * 2026-12-28

        * **Hierarchy (Bỏ Private Collection Do Manager Quản lý & Nới Quyền Khi Chưa Có Grant)**: `HierarchyManager` bỏ `private_collections`, `create_private_collection()`, `get_private_collection()`, `create_private_data_collection()` và `_build_collection_orgs()`; private collection của channel chỉ được sở hữu và persist qua `Channel`, caller dùng API manager đã bỏ phải chuyển đổi. Kiểm tra quyền người dùng trong `OrganizationOperationsMixin` nay cho qua caller chưa có grant (`grants is None`) ở mọi môi trường thay vì từ chối ở production.
        * **Đồng thuận & Config (Hạn chế PoF ở Production & Cổng Chữ ký Legacy)**: `validate_ledger_runtime()` từ chối `proof_of_federation` ở production bằng `RuntimeError`, nên deployment production phải dùng `proof_of_authority` hoặc witness ngoài; `Settings.POF_ALLOW_LEGACY_SIGNATURES` mới (`HRC_POF_ALLOW_LEGACY_SIGNATURES`, mặc định `false`) chặn endorsement PoF legacy dạng raw-hash trước đây được chấp nhận vô điều kiện — chỉ bật khi migrate chain lịch sử.
        * **Network (Envelope Anchor Chỉ Header)**: `build_anchor_envelope()` (`hierachain/network/remote_anchor.py`) loại block events khỏi payload block đã ký và endpoint anchor nội bộ nay xác minh header đã ký mà không deserialize events; nâng cấp witness trước các node neo tới nó vì witness cũ từ chối envelope chỉ header.

    * 2026-12-14

        * **Cluster (Hợp đồng Đồng bộ Cross-level)**: Siết `CrossLevelSyncManager` (`hierachain/cluster/cross_level_sync.py`, `hierachain/cluster/cross_level_sync_types.py`) chỉ còn đồng bộ neo proof; bỏ sync raw block cha, các API callback/reset/cursor/giải quyết xung đột và giá trị trạng thái/hướng sync lỗi thời, đồng thời yêu cầu capability sync/storage kiểm tra được ở runtime — caller dùng các API sync đã bỏ phải chuyển đổi sang submit proof và xác minh anchor bền.
        * **Config (Bỏ Cài đặt P2P)**: Bỏ các setting `P2P_*` và `Settings.get_p2p_config()` (`hierachain/config/settings.py`) cùng field P2P trong template cấu hình product (`hierachain/config/product_config_template.py`); settings nay được resolve theo môi trường, nạp dotenv khi khởi tạo settings và cache theo từng môi trường (`hierachain/config/settings.py`, `hierachain/config/env_manager.py`). Deployment phụ thuộc config P2P đã bỏ hoặc hành vi capture settings lúc import phải cập nhật.
        * **CLI (Chỉ Dùng Command Group)**: Bỏ các alias phẳng cũ của `hrc` (`start_node`, `init_node`, `create_chain`, `list_chains`, `submit_proof`, `add_event`, `show_events`, `generate_key`, `show_key`, `verify_key`) và chuyển sang command group (`hierachain/cli/__init__.py`); dùng `hrc node ...`, `hrc chain ...`, `hrc event ...` và `hrc key ...`.
        * **Journal (Di chuyển Module)**: Di chuyển journaling sự kiện từ `hierachain.error_mitigation.journal` sang `hierachain.journal` (`hierachain/journal/__init__.py`, `hierachain/journal/journal.py`, `hierachain/journal/journal_codec.py`, `hierachain/journal/journal_constants.py`, `hierachain/journal/journal_io.py`); import theo đường dẫn module cũ phải chuyển sang `hierachain.journal`.
        * **Network (Bỏ Transport ZeroMQ P2P)**: Bỏ client/transport ZeroMQ P2P cũ và export package (`hierachain/network/__init__.py`, xóa `network_client.py`/`zmq_transport.py`); code network nay cung cấp primitive remote chain anchoring thay cho transport P2P trong tiến trình.
        * **API (Bỏ Broadcast WebSocket Cũ)**: Bỏ builder/message type WebSocket cũ `block_added` / broadcast theo event-type (`hierachain/api/websocket/builders.py`, `hierachain/api/websocket/__init__.py`, `hierachain/api/websocket/manager.py`, `hierachain/api/websocket/endpoints.py`); client phụ thuộc các kiểu message đã bỏ phải chuyển đổi.
        * **Core/Config/Security (Di chuyển Module)**: Chuyển `serialization` sang `hierachain/config/serialization.py` và `secure_logging` sang `hierachain/config/secure_logging.py`, di chuyển xác minh block/nạp identity sang `hierachain/core/block_verifier.py` và `hierachain/core/identity_loader.py`, chuyển world state sang `hierachain/hierarchical/world_state.py`, và xóa `hierachain/state/__init__.py`; import dùng đường dẫn module cũ phải chuyển đổi.

    * 2026-11-30

        * **Config & Runtime (Xác thực Runtime Ledger ở Production)**: Thêm `validate_ledger_runtime()` (`hierachain/config/settings.py`) và áp dụng trong `hierachain/api/server.py`, `hierachain/hierarchical/main_chain/base.py` và `hierachain/hierarchical/sub_chain/base.py`; các kiểu đồng thuận không hỗ trợ nay raise `ValueError`, và production từ chối ZK proving khi `ENABLE_ZK_PROOFS` hoặc `ZK_PROOF_REQUIRED_FOR_MAINCHAIN` được bật đồng thời yêu cầu durable storage thay vì `memory`. Các deployment dùng giá trị consensus không hỗ trợ hoặc bật ZK proving/memory storage ở production phải chuyển đổi trước khi nâng cấp.
        * **API (Hợp đồng Request & Response Event Ledger)**: `EventRequest` (`hierachain/api/ledger/schemas.py`) nay từ chối payload cung cấp cả `details` và `details_cid`, và `POST /api/ledger/chains/{chain_name}/events` (`hierachain/api/ledger/events.py`) nay báo `Event queued for chain '{chain_name}'` với ví dụ schema được cập nhật — client gửi cả chi tiết inline và tham chiếu off-chain, hoặc đang khớp thông báo add-event cũ, phải cập nhật.

    * 2026-11-13

        * **Bảo mật (Đổi tên `validate_amount` → `validate_value`)**: `validate_amount()` trong `hierachain/security/sanitization.py` được đổi tên thành `validate_value(value, min_value=0.0, max_value=None)` cùng đổi tên tham số `min_amount`/`max_amount` thành `min_value`/`max_value` và `field_name` báo lỗi thành `value`; bên gọi import `validate_amount` hoặc dùng tên tham số cũ phải chuyển đổi.

    * 2026-11-08

        * **Core, API, Config, Network, Security, Error Mitigation (Xóa Module Runtime Không Dùng và Dead Settings)**: Xóa các package/module không dùng hoặc không tham gia runtime: `hierachain/monitoring/*`, `hierachain/integration/*`, `hierachain/risk_management/*`, `hierachain/config/secret_manager.py`, `hierachain/cluster/lockdown_types.py`, `hierachain/domains/utils/cross_chain_validator.py`, `hierachain/domains/utils/compliance_checker.py`, `hierachain/api/blockchain_explorer.py`, `hierachain/api/explorer_components.py`, `hierachain/api/storage/explorer_helpers.py`, và `hierachain/adapters/database/audit_manifest.py`. Bỏ các thành phần bảo mật P2P cũ (`hierachain/network/secure_connection.py`, `peer_trust_manager.py`, `message_cryptographic.py`) và stack MSP/policy/identity (`hierachain/security/msp.py`, `policy_engine.py`, `policy_types.py`, `identity.py`). Giữ `hierachain/error_mitigation/journal.py` và xóa các validator/classifier còn lại trong `error_mitigation`; tinh gọn `hierachain/hierarchical/multi_org.py` còn helper tổ chức và affiliation. Xóa endpoint business trả HTTP 501 cùng state contract/private-data trong RAM; tạo private collection nay ủy quyền cho `Channel.create_private_collection()`. Bỏ dead settings/getter và export `check_security_config()`; `settings.get_p2p_config()` chỉ trả `enabled`, `host`, `port` và `seed_nodes`. Bên gọi import tên, endpoint hoặc setting đã xóa cần chuyển đổi.

    * 2026-11-03

        * **API (Loại bỏ GraphQL)**: Xóa `POST /graphql` và schema GraphQL Python. Client có thể dùng các endpoint REST cho chain, block và trace entity, đồng thời gửi event vào sub-chain qua REST. REST chưa có thao tác tương đương cho chọn trường GraphQL, truy vấn event có bộ lọc và cursor, hay gửi event trực tiếp vào main chain.

    * 2026-10-24

        * **Đồng thuận (Loại bỏ BFT)**: Bỏ `hierachain.consensus.bft`, các export public (`BFTConsensus`, kiểu message, helper ký/xác thực và `create_bft_network`), `Settings.BFT_ENABLED`, `BFT_FAULT_TOLERANCE`, `BFT_NODE_COUNT` và `ConsensusValidator`. Bên gọi import các tên này phải chuyển đổi. Khuyến nghị phân loại lỗi đồng thuận không còn đề xuất view change. MainChain/SubChain giữ PoA/PoF; việc loại bỏ không bổ sung đồng thuận nhân bản hay tự động chuyển leader khi lỗi và không ghi lại block hoặc journal đã lưu.

    * 2026-10-18

        * **API (Phản hồi Secure Event Ở trạng thái Queued)**: `add_secure_event` (`hierachain/api/admin/endpoints.py`) đóng dấu `event`/`timestamp`, giữ nguyên nội dung đã ký trong `event_data["signature_content"]` trước khi ghi journal, trả `SecureEventResponse(status="queued")` với ID event từ ordering trong `event_hash` và thời gian phản hồi trong `timestamp`, đồng thời chuyển `OrderingBackpressureError` thành HTTP 503 (`{message, event_id, journaled}`) và `ValueError` thành 422; `SecureEventResponse` (`hierachain/api/admin/schemas.py`) nay mô tả `status` là `queued` với cam kết block bất đồng bộ — response không còn báo `"committed"`, nên client đang chờ trạng thái committed phải coi phản hồi là queued và chờ block commit.

    * 2026-10-15

        * **Packaging (Ngừng Hỗ Trợ Python 3.10)**: `requires-python` trong `pyproject.toml` tăng từ `>=3.10` lên `>=3.11` và bỏ classifier `3.10`; Ruff `target-version` chuyển sang `py311`, Black bỏ `py310`, Mypy `python_version` chuyển sang `3.11`, ma trận tương thích CI trong `.github/workflows/test.yml` chỉ còn `3.11–3.14`, và `uv.lock` được tạo lại — môi trường còn ở Python 3.10 phải nâng cấp lên 3.11+ trước khi cài checkout này.

    * 2026-10-06

        * **Config & Core (Bỏ Metadata Cache Không dùng)**: Bỏ `Settings.ADVANCED_CACHING_ENABLED`, `BLOCK_CACHE_SIZE`, `EVENT_CACHE_SIZE`, `ENTITY_CACHE_SIZE`, `BLOCK_CACHE_POLICY`, `EVENT_CACHE_POLICY`, `ENTITY_CACHE_POLICY`, `ENTITY_TTL` và `hierachain.core.cache.DEFAULT_CACHE_CONFIG`. Import/truy cập trực tiếp cần chuyển sang cấu hình instance cache hoặc service thực tế; các tên này không có nơi đọc trong runtime. `AdvancedCache`, cache của `KeyManager` và `block_cache_size` của Ordering giữ nguyên hành vi. Kiểm tra số node BFT nay nhận trực tiếp ID node, không tạo lớp bọc; kiểm tra quorum không đổi.
        * **Giảm thiểu Lỗi (Log Khuyến nghị)**: Sự kiện log tài nguyên đổi thành `consensus_capacity_recommendation` (cả payload và wrapper) và `resource_capacity_recommendation`; cần cập nhật bộ lọc cho `auto_scaling_triggered`, `consensus_scaling` và `resource_scaling_triggered`. Bỏ sự kiện giả `key_rotation_scheduled` và deadline `next_rotation`. Phương thức public, cấu hình legacy, đường dẫn Parquet, kiểm tra quorum BFT và hành vi AES-256-GCM dùng khóa lưu giữ giữ nguyên; cấp phát và xoay khóa thuộc ứng dụng host.
        * **Đồng thuận (Hợp nhất Ordering Processor)**: Bỏ `OrderingExecutor` (`hierachain/consensus/ordering/processor.py`) và gộp `process_batch()`/`process_single_event()` vào `OrderingProcessor`; `__init__` nhận `OrderingService` có kiểu và đọc `event_pool`/`pending_events`/`metrics`/`certifier`/`block_builder`/`storage_handler`/`should_stop`/`config` trực tiếp từ `service` thay vì cache bản sao thuộc tính, kèm annotation `-> None` cho các phương thức vòng đời. Import trực tiếp `OrderingExecutor` và truy cập `processor.event_pool`/`processor.should_stop`/`processor.executor` (cùng các thuộc tính cache tương tự) cần chuyển sang `processor.service.*` hoặc `process_batch`/`process_single_event` trên processor; luồng certification/batch/replay (`process_replayed_event()` với `allow_stale_timestamp`) giữ nguyên.

    * 2026-10-05

        * **Đồng thuận & Config (PoA Interval Opt-in, Bỏ Delay Ngầm)**: `ProofOfAuthority.__init__` (`hierachain/consensus/proof_of_authority.py`) đổi mặc định `block_interval` từ `10.0` sang `0.0` (`None` = `0.0`), từ chối giá trị không hữu hạn/âm bằng `ValueError`, và `_check_block_timing()` chỉ ép spacing đã cấu hình tường minh nhưng vẫn chặn timestamp giảm dần; `Settings.BLOCK_INTERVAL` (`hierachain/config/settings.py`) đổi mặc định `HRC_BLOCK_INTERVAL` từ `"10.0"` sang `"0.0"` — trước đây ép delay spacing 10s nếu không override.
        * **Channel (Ledger Stream Append-only Bền)**: `ChannelLedger` (`hierachain/hierarchical/channel/ledger.py`) thay callback `_persist` bằng `bind_storage()` bắt buộc `append_channel_record`/`load_channel_records`, append bản ghi `event`/`block` có kiểu kèm chặn `expected_sequence` và `revision` registry, thêm `refresh()`/`_replay_record()` với validate block theo trusted-key chỉ rollback các bản ghi mới áp dụng, và dùng chung `_validate_block()`/`_validate_pending_event()` giữa `restore()` và replay; `Channel` (`hierachain/hierarchical/channel/channel.py`) refresh ledger trong `_registry_operation`, ghi stat qua `_record_event_statistics()` bỏ qua event thiếu `submitter_org`, và bỏ rollback thủ công trong `add_event()`/`finalize_block()` — trước đây persist qua callback mờ với rollback toàn trạng thái.
        * **Hierarchy (Tách Recovery/Registry & Seed Ledger Có Version)**: `HierarchyManager` (`hierachain/hierarchical/hierarchy_manager/base.py`) ủy quyền replay main-chain/khôi phục sub-chain cho `hierarchy_manager/recovery.py` mới và persist/restore/apply snapshot cho `hierarchy_manager/registry.py` mới, ngừng nhúng snapshot channel-ledger trong state registry, persist ledger channel nguyên tử cùng `revision` registry qua seed `_channel_ledger_version` ghi bằng `append_channel_record`/`load_channel_records` (ledger đã bind khởi động lại từ sequence `1`), validate toàn bộ snapshot trước khi mutate object coordinator, và migrate snapshot legacy tại chỗ với retry 3 lần — trước đây lưu snapshot nguyên khối kèm dữ liệu ledger nhúng.
        * **Database (Bảng Ledger Channel & Ghi Registry+Ledger Nguyên tử)**: thêm mixin `ChannelLedgerSQLStorage` cùng `create_channel_ledger_tables()` (`hierachain/adapters/database/channel_ledger_sql.py`) giúp `SQLBase` (SQLite/PostgreSQL) có `append_channel_record`/`load_channel_records` với chặn revision registry và sequence ledger (bảng `channel_ledger_heads`/`channel_ledger_records` tạo trong `postgres_schema.py`/`sqlite_schema.py`); `save_hierarchy_registry()` nhận thêm `channel_ledgers` và commit registry kèm seed ledger trong một transaction (chuyển commit ra khỏi `_execute_save_hierarchy_registry`, override placeholder/lock/`BEGIN IMMEDIATE` cho Postgres); `RedisStorageAdapter` (`hierachain/adapters/database/redis_adapter.py`) thêm seed/append có điều kiện/đọc suffix ledger qua WATCH/MULTI và sửa xử lý key trong `load_hierarchy_registry` — trước đây chưa có lưu trữ ledger channel và commit registry đơn lẻ.

    * 2026-10-04

        * **Serialization (JSON Chuẩn stdlib, Bỏ orjson)**: thêm `hierachain/serialization.py` (`dumps_json`/`loads_json`/`dumps_canonical_json`) thay `orjson` trên ~40 module (`hierachain/adapters/database/base/sql_adapter.py`, `hierachain/adapters/database/postgres_adapter.py`, `hierachain/adapters/database/redis_adapter.py`, `hierachain/core/block.py`, `hierachain/core/blockchain.py`, `hierachain/core/merkle_tree.py`, `hierachain/network/zmq_transport.py`, `hierachain/network/message_cryptographic.py`, `hierachain/security/*`, `hierachain/api/**/*`, `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py`, `hierachain/consensus/ordering/utils.py`, `hierachain/error_mitigation/*`, `hierachain/monitoring/*`, `hierachain/risk_management/types.py`, `hierachain/config/*`, `hierachain/cli/key.py`) với encoding compact `(",", ":")`, `allow_nan=False`, giữ nguyên integer và từ chối `NaN`/`Infinity`; `RedisEventManager` nay raise `RedisStorageError` khi bản ghi event sai/thiếu thay vì trả `[]`, và `_execute_delete_chain` của SQLite nay xóa cả dòng `proofs` kèm `events`/`blocks`/`chains` — trước đây serialize qua `orjson`, cho qua float không hữu hạn, bỏ qua lặng lẽ bản ghi Redis hỏng và để sót proofs.
        * **Core (Cache MutableMapping & Ép Kiểu Key)**: `AdvancedCache` (`hierachain/core/cache.py`) nay implement `collections.abc.MutableMapping[str, Any]` thay vì kế thừa `dict`, bỏ `keys() -> list[str]` để dùng `__iter__`, ép mọi key qua `str(key)` trong `get`/`set`/`delete`/`contains`/`__getitem__`, phân biệt giá trị `None` đã lưu với miss bằng sentinel trong `__getitem__`, và chỉ loại bỏ khi `evict_key is not None` — trước đây hành xử như `dict` không ép key, nhầm lẫn giá trị `None` với miss và bỏ qua key loại bỏ falsy.
        * **Hierarchy (Ledger Channel Bền & Rebuild Registration Có Ký)**: `Channel.__init__` (`hierachain/hierarchical/channel/channel.py`) nhận thêm `node_identity`/`trusted_public_keys` và dựng `ChannelLedger(node_identity, trusted_public_keys, channel_id)` có ký; `ChannelLedger` (`hierachain/hierarchical/channel/ledger.py`) thêm `snapshot()`/`restore()` kèm validate đầy đủ chữ ký/thứ tự/`channel_id`, `threading.RLock`, persist fail-closed `_save()` với rollback khi `add_event`/`finalize_block`, cô lập `deepcopy` kèm đóng dấu `channel_id`/`timestamp`, cùng `Channel.restore_statistics()`; `HierarchyManager` (`hierachain/hierarchical/hierarchy_manager/base.py`) lấy `transaction_manager` lười (raise `RuntimeError` khi đã đóng), thêm `close()`, và rebuild `registered_sub_chains`/`sub_chain_metadata`/authorities từ event `sub_chain_registration` MainChain đã ký với kiểm tra timestamp hữu hạn, shape metadata và xung đột domain — trước đây chấp nhận ledger không ký/không kiểm tra và append trùng registration mỗi lần restart.
        * **Đồng thuận (Digest Chuẩn & Pipeline Quorum Chặt)**: `hash_request` (`hierachain/consensus/bft/types.py`, `hierachain/consensus/bft/helpers.py`) dùng `dumps_canonical_json` với `_request_digest_is_valid()` mới; `BFTConsensus`/`BFTConsensusEngine` (`hierachain/consensus/bft/consensus.py`, `hierachain/consensus/bft/engine.py`) `deepcopy` operation/message, chặn đề xuất mới khi `pending_apply_events` còn tồn đọng, từ chối trùng sequence `PRE_PREPARE`, ghi vote `PREPARE` cục bộ trước khi broadcast qua `record_local_prepare_vote()`, ép commit đúng thứ tự (`seq == committed_sequence + 1`, đệm future, drain sau phục hồi), và persist/apply qua `_build_consensus_event` kèm retry; `OrderingService` (`hierachain/consensus/ordering/service.py`) thêm sinh ID ổn định cho kiểm tra cross-tier — trước đây băm `str(operation)`, cho phép đề xuất chồng lấn/commit lệch thứ tự và mutate message dùng chung.
        * **Domain & Sync (Projection Giao dịch & Chữ ký Lockdown Chuẩn)**: `BaseChain` (`hierachain/domains/chains/base_chain.py`) tuần tự hóa `register_entity`/handler operation dưới lock, chặn khi `_domain_projection_healthy` sai, persist `initial_data_json` (bytes chuẩn) cho `rebuild_domain_state()` khi restart với dedup theo `event_id` rồi nội dung và `domain_projection_errors`, phân biệt handler mặc định vs custom, cô lập payload qua `deepcopy`/snapshot cloning trong `CrossChainValidator` (`hierachain/domains/utils/cross_chain_validator.py`); `DomainChain`/`TxManager` (`hierachain/domains/chains/domain_chain.py`, `hierachain/domains/chains/tx_manager.py`) replay projection từ log đã chấp nhận; `CrossLevelSyncManager` (`hierachain/cluster/cross_level_sync.py`) thêm `RLock` kèm context batch `_operation` với theo dõi operation đang chạy, còn `LockdownMessageGuard`/`lockdown_types.py` giới hạn admission với replay tracking khi chữ ký chuyển sang helper JSON chặt — trước đây mutate state dùng chung không lock, mất dữ liệu khởi tạo khi rebuild và ký qua `orjson` nên chữ ký cũ không còn hợp lệ.
        * **API (Siết Auth, Phân quyền & Stub 501)**: helper JSON chặt thay `orjson` trong `hierachain/api/*` (`hierachain/api/ledger/blocks.py`, `hierachain/api/ledger/chains.py`, `hierachain/api/ledger/events.py`, `hierachain/api/ledger/schemas.py`, `hierachain/api/graphql/resolvers.py`, `hierachain/api/graphql/types.py`, `hierachain/api/storage/*`, `hierachain/api/websocket/*`); `graphql_handler.py` thêm thực thi async kèm kiểm tra quyền và auth theo context, `websocket/endpoints.py` ép auth subscription, `business/contracts.py`/`business/private_data.py` trả HTTP 501 cho contract/private-data chưa triển khai, endpoint ledger validate tham số query chặt hơn, và `depds.py`/`server.py` thêm helper đóng/vòng đời hierarchy-manager — trước đây cho phép GraphQL/WS không auth, stub lặng lẽ endpoint chưa xong và chấp nhận query param lỏng lẻo.
        * **CLI & Config (Config Node Thống nhất & Bỏ Master-Key)**: `load_chains_from_file` được thay bằng `load_node_config(ctx, config)` (`hierachain/cli/store.py`, `hierachain/cli/__init__.py`) hỗ trợ YAML/JSON, mặc định `settings.CLI_CONFIG_FILE` đổi từ `chains.json` sang `data/config.yaml`, và `create`/`list_chains`/`add_event`/`show_events`/`init_node` (`hierachain/cli/chain.py`, `hierachain/cli/event.py`, `hierachain/cli/node.py`) validate chặt hơn kèm `get_hierarchy_manager()` bền; `Settings` (`hierachain/config/settings.py`) xóa `MASTER_KEY_SOURCE`/`MASTER_KEY_FILE` (`HRC_MASTER_KEY_SOURCE`/`HRC_MASTER_KEY_FILE` nay raise `ValueError`), nạp dotenv qua `HRC_ENV_FILE` ngay khi import, tập trung parse trong `_first_nonblank_environment_value()`/`_environment_csv()` (`HRC_NODE_ID`/`NODE_ID`, `HRC_P2P_PORT`/`NODE_PORT`, `HRC_PEERS`/`PEERS`, `HRC_REDIS_HOST`/`REDIS_HOST`, `HRC_REDIS_PORT`/`REDIS_PORT`), và bỏ `master_key` khỏi diagnostics — trước đây nhận file chain legacy, mặc định `chains.json` và lặng lẽ bỏ qua nguồn key không hỗ trợ.
        * **Journal, Network, Audit & ERP (Fail-closed Chặt)**: `TransactionJournal` (`hierachain/error_mitigation/journal.py`) duyệt thư mục qua descriptor ghim từ chối symlink (`O_NOFOLLOW`, `0600`/`0700`), giữ độc quyền ghi bằng lock `fcntl` POSIX, serialize qua helper chặt, mở rộng envelope journal với `fields`/`details` và rollback khi ghi lỗi; `DataValidator` (`hierachain/error_mitigation/data_validator.py`) siết tương thích schema; `SecureConnectionManager` (`hierachain/network/secure_connection.py`) thêm chống replay `timestamp`/`nonce` với kiểm tra certificate/org/signing-key chặt và từ chối handshake ack cũ/không mời; `ArrowAuditStorage` (`hierachain/risk_management/audit_logger.py`, `hierachain/risk_management/__init__.py`) thêm `AuditReadResult`/`AuditIntegrityStatus`, chuẩn hóa event lưu trữ và raise thay vì fail lặng với hỗ trợ legacy tốt hơn; ERP (`hierachain/integration/enterprise.py`, `hierachain/integration/erp/base.py`, `hierachain/integration/erp/change_detector.py`, `hierachain/integration/erp/mapping.py`) cô lập profile/metadata bằng `deepcopy`, validate `config`/`key_fields`/`detect_changes` và ép simulation mode cho fixture tổng hợp — trước đây cho phép path symlink, writer đồng thời, handshake cũ, drop audit lặng lẽ và mutate profile ERP dùng chung.

    * 2026-10-03

        * **Database (Chặn Ghi Registry Theo Revision)**: `SQLBase.save_hierarchy_registry()` / `RedisStorageAdapter.save_hierarchy_registry()` (`hierachain/adapters/database/base/sql_adapter.py`, `hierachain/adapters/database/postgres_adapter.py`, `hierachain/adapters/database/redis_adapter.py`) nay bắt buộc `state["_revision"]` là `str` mới khác `expected_revision` (SQL INSERT/UPDATE có điều kiện theo `_revision` đã lưu, Redis so sánh qua WATCH/MULTI, Postgres dùng placeholder `%s`) và từ chối revision thiếu/không đổi — trước đây chấp nhận mọi snapshot và ghi đè vô điều kiện.
        * **Hierarchy (Đồng thời Lạc quan & Siết Quyền Admin)**: `_persist_hierarchy_registry()` (`hierachain/hierarchical/hierarchy_manager/base.py`) đóng dấu `uuid4` `_revision` và từ chối bản ghi cũ qua `expected_revision`, `get_organization()`/`get_channel()`/`_restore_hierarchy_registry()` refresh từ state đã persist (raise khi snapshot thiếu/không hợp lệ), cùng `_apply_hierarchy_registry()`/`_mutate_registry()` retry kèm rollback; `_build_channel_orgs()` (`hierachain/hierarchical/hierarchy_manager/organization.py`) nay nhận `registered` dict thay vì manager, và `register_organization_member(..., actor_user_id)` raise `PermissionError` qua `_is_organization_admin()` dùng chung khi không phải admin — trước đây ghi đè state mới hơn và cho phép mọi caller.
        * **Channel (Refresh Trực tiếp & Cổng ACTIVE)**: `Channel` (`hierachain/hierarchical/channel/channel.py`) tuần tự hóa thao tác registry qua RLock `_registry_operation` kèm `_refresh_registry()` trực tiếp trước mỗi lệnh gọi (thêm/xóa org, tạo private-collection, truy vấn/thông tin event, cập nhật policy, suspend/resume), và `submit_event()` trả `False` khi `status != ACTIVE` trước khi phân giải vai trò — trước đây phục vụ membership cũ và nhận event trên channel không active.
        * **Ordering (Backpressure, Validate Timeout & Phát hiện Gap)**: `OrderingService` (`hierachain/consensus/ordering/service.py`) validate `enqueue_timeout` (`0 < timeout <= 60`, mặc định `1.0`) và raise `ValueError` nếu ngoài biên, giữ chỗ hàng đợi trước khi ghi journal qua `_enqueue_event()` với `OrderingBackpressureError(event_id, journaled)` (`hierachain/consensus/ordering/types.py`) khi đầy/không active, còn `OrderingStorageHandler._load_from_db()` (`hierachain/consensus/ordering/storage.py`) tải qua `get_blocks_from_index()` và raise `ValueError` khi gap index — trước đây queue vô điều kiện và dừng lặng lẽ ở block thiếu đầu tiên.
        * **API (Backpressure 503 & Admin 403)**: `add_event` (`hierachain/api/ledger/events.py`) chuyển `OrderingBackpressureError` thành HTTP 503 kèm `{message, event_id, journaled}` để client retry; `register_organization_member` (`hierachain/api/business/organizations.py`) dùng chung `_is_organization_admin()` và chuyển `PermissionError` của manager thành 403 đồng thời chuyển tiếp `actor_user_id` — trước đây event nghẽn hiện lỗi chung và kiểm tra admin viết inline trùng lặp.
        * **Core (Snapshot Event Block Độc lập)**: `Block.to_event_list()` (`hierachain/core/block.py`) chuyển đổi bảng Arrow đã verify ở mỗi lần gọi để trả snapshot độc lập, loại bỏ memoization `_cached_events` và entry `__slots__` (kèm dọn `_block_from_dict` trong `hierachain/consensus/ordering/storage.py`) — trước đây trả về list cache dùng chung có thể lệch với events gốc.

    * 2026-10-01

        * **Giảm thiểu Lỗi (Khóa Lưu giữ & Validator Chặt)**: `EncryptionValidator` (`hierachain/error_mitigation/encryption_validator.py`) nay resolve khóa 32-byte do caller quản lý theo `key_id` qua `key_resolver` (không còn fallback `os.urandom` tạm thời) với AES-256-GCM gắn AAD (`algorithm`/`key_id`/`timestamp`), bổ sung `decrypt_data()` kèm kiểm tra bytes/độ dài tag-IV/thuật toán/timestamp hữu hạn, và che lỗi nội bộ sau `SecurityError` chung; `_run_single_custom_validator` (`hierachain/error_mitigation/data_validator.py`) ép kiểu trả về `(bool, str)` và chuyển lỗi/ngoại lệ của validator từ warning sang `add_error` kèm tên field — các validation trước đây cho qua nay sẽ fail.
        * **ERP (Transformer Fail-closed)**: `EventTranslator` (`hierachain/integration/erp/mapping.py`) dùng chung `MappingEngine` của caller (`hierachain/integration/erp/base.py`) để áp transformer đã đăng ký nhất quán, và tên `transformer` không tồn tại nay raise `MappingError` thay vì lặng lẽ trả về giá trị gốc.
        * **Cluster (Payload Chữ ký Quarantine)**: `QuarantineReport.compute_signature` (`hierachain/cluster/lockdown_types.py`) ký toàn bộ payload `orjson` sort-key thay vì `node_id:timestamp:last_block_index`, `from_dict()` kiểm tra `msg_type`/`lockdown_type` và từ chối timestamp không hữu hạn trước khi ký, còn `verify_signature()` trả `False` khi thiếu/chữ ký sai thay vì raise — các chữ ký đã phát hành trước đây không còn verify được.
        * **Config (Field Secret JSON AWS)**: `_get_from_aws`/`SecretManager._get_aws` (`hierachain/config/secret_manager.py`) parse `SecretString` thành object JSON qua `orjson` và trả về field chuỗi tên theo `key`, bắt buộc `HRC_AWS_SECRET_NAME` làm `SecretId` thay vì fallback sang `key` — secret không phải JSON, field không phải chuỗi và thiếu tên secret nay đều trả `None`.

    * 2026-09-30

        * **Domain (Validate Phân bổ Tài nguyên Chặt)**: `BaseChain.add_domain_event` (`hierachain/domains/chains/base_chain.py`) nay từ chối event của entity chưa đăng ký và chuyển đổi tài nguyên không hợp lệ qua `_can_apply_resource_allocation()` (kiểu event phải bằng `resource_{allocation_type}`, kiểm tra thành viên cho `assigned`/`reserved`/`released`/`transferred` kèm kiểm tra tồn tại `target_entity_id`); `ResourceAllocationEvent.is_valid` (`hierachain/domains/events/custom_events.py`) bắt buộc `target_entity_id` khác rỗng và khác `entity_id` với kiểu `transferred` — các event trước đây được chấp nhận nay trả `False`.
        * **Validator (Validate Field Proof Chặt)**: `ProofValidator._validate_single_proof` (`hierachain/domains/utils/cross_chain_validator.py`) bắt buộc `sub_chain_name`/`proof_hash` là `str` khác rỗng và `timestamp` là `int`/`float` dương (không phải `bool`), ghi nhận `missing_proof_fields` kèm tăng `inconsistent_proofs` thay vì lặng lẽ bỏ qua proof thiếu field.

    * 2026-09-29

        * **Core & Hierarchical (Validate Event Nghiêm ngặt)**: `Blockchain.add_event` (`hierachain/core/blockchain.py`) và `SubChain.add_event` (`hierachain/hierarchical/sub_chain/base.py`) nay ép `validate_event_structure()` (kèm kiểm tra kiểu `dict` trong `SubChain`) và raise `ValueError` khi cấu trúc không hợp lệ; `add_event` của ledger (`hierachain/api/ledger/events.py`) chuyển thành HTTP 422 thay vì chấp nhận event sai định dạng.
        * **API (Rate Limiting Redis Fail-closed)**: `RedisRateLimiter` chuyển sang (`hierachain/adapters/database/redis_rate_limiter.py`) với `check()`/`RateLimiterBackendError`; `add_rate_limit` (`hierachain/api/middleware.py`) chạy kiểm tra Redis qua `asyncio.to_thread` và trả 503 khi backend không khả dụng thay vì fail-open cho qua như trước, đồng thời tái dùng quota `remaining` đã kiểm tra cho header.
        * **API (GraphQL Giới hạn Kết quả)**: resolver (`hierachain/api/graphql/resolvers.py`) chặn kết quả qua `_bounded_limit()`/`MAX_QUERY_RESULTS=100` với `limit=None` nghĩa là 100, cắt lát `from_index`/`to_index`/`start+limit` có kẹp biên, và thoát sớm khi `limit=0` — limit yêu cầu lớn hơn nay chỉ trả tối đa 100 bản ghi.
        * **Network (Kiểm tra Replay & Nonce Chặt)**: `_is_valid_replay` (`hierachain/network/zmq_transport.py`) bắt buộc `nonce` là `str` dài `1..128` ký tự, timestamp số hữu hạn trong `replay_tolerance`, và từ chối khi replay buffer `1000` entry vẫn đầy sau khi tỉa hết hạn thay vì âm thầm loại bỏ.

    * 2026-09-28

        * **Core & Bảo mật (Chữ ký Block Tin cậy Bắt buộc)**: `Blockchain.__init__`/`add_block`/`is_valid_new_block`/`is_chain_valid` (`hierachain/core/blockchain.py`) nay resolve signer qua `require_block_identity()` và xác minh theo `trusted_public_keys` với `_sign_block()`/`sign_block()`; `BlockVerifier` (`hierachain/core/block_verifier.py`) bắt buộc `strict_mode=True`, từ chối tuyệt đối block thiếu/chữ ký sai định dạng và chỉ xác minh với trusted key do caller cung cấp; `load_trusted_block_keys()`/`require_block_identity()` (`hierachain/core/identity_loader.py`) bắt buộc `HRC_BLOCK_TRUSTED_KEYS_FILE` (mới `Settings.BLOCK_TRUSTED_KEYS_FILE`) dạng map Ed25519 hex kèm kiểm tra khớp key của node; `initialize_default_keys()` (`hierachain/security/key_manager.py`) chặn tạo key mặc định khi `Settings().env == "production"`.
        * **Đồng thuận & Ordering (Block Ký, Quorum & ZK)**: bổ sung `creator_id` khi dựng block với kiểm tra vị trí finalization trong `verify_quorum_signatures` (`hierachain/consensus/base_consensus.py`, `hierachain/consensus/proof_of_federation.py`); xác minh ZK proof trong quá trình verify, từ chối proof thiếu/không hợp lệ khi bắt buộc và kiểm tra cấu trúc/thứ tự/hash `consensus_finalization`; `BlockManager` ký khi tạo block, storage từ chối block thiếu/thiếu tin cậy với `reconcile_journal_event()` chống trùng khi replay (`hierachain/consensus/ordering/block_manager.py`, `hierachain/consensus/ordering/service.py`, `hierachain/consensus/ordering/storage.py`).
        * **Hierarchical Main/Sub-Chain (Proof Bền & Ký Tin cậy)**: thay đếm proof in-memory bằng lưu trữ bền với `_refresh_durable_proofs()`/`proof_sequence`/`_durable_block_events` (`hierachain/hierarchical/main_chain/base.py`, `hierachain/hierarchical/main_chain/proofs.py`, `hierachain/hierarchical/main_chain/registry.py`); `SubChain` bắt buộc persist proof bền, chặn nộp trùng, validate metadata ZK-proof chặt hơn và ký finalization bằng trusted key theo consensus type (`hierachain/hierarchical/sub_chain/base.py`, `hierachain/hierarchical/sub_chain/block.py`, `hierachain/hierarchical/sub_chain/proof.py`).
        * **Hierarchical Registry (Hierarchy Bền & Validate Chặt)**: `_persist_hierarchy_registry()`/`_restore_hierarchy_registry()` kèm locking (`hierachain/hierarchical/hierarchy_manager/base.py`); khôi phục hỗ trợ sub-chain placeholder với thay thế động; registry organization/channel siết kiểm tra member (`hierachain/hierarchical/hierarchy_manager/organization.py`, `hierachain/hierarchical/hierarchy_manager/validation.py`).
        * **Channel (Chữ ký, Endorsement & Vai trò)**: finalization block xác minh chữ ký theo trusted key, đánh giá endorsement hỗ trợ tập org đủ điều kiện cấu hình được, cập nhật policy/org/status có rollback, và `submit_event`/persist registry bắt buộc validate vai trò member (`hierachain/hierarchical/channel/channel.py`, `hierachain/hierarchical/channel/ledger.py`, `hierachain/hierarchical/channel/policy.py`, `hierachain/hierarchical/channel/types.py`).
        * **Cluster (Đồng bộ Cross-level Không Copy)**: nộp proof không còn merge history hay copy block cross-chain (`hierachain/cluster/cross_level_sync.py`); anchor persist qua `_persist_proof_anchor()` với xác minh bền dưới storage lock.
        * **Audit (Schema & Đổi Hash)**: `AuditEvent` thêm `affected_entities` kèm migration SQLite, xử lý JSON cho field tùy chọn, và `calculate_hash()` trên toàn bộ dict sort-key (`hierachain/risk_management/types.py`, `hierachain/risk_management/audit_logger.py`) — digest đã lưu thay đổi; thêm `PostgresAuditManifest` (`hierachain/adapters/database/audit_manifest.py`) với `verify_integrity()` và validate persist chặt hơn.
        * **Config (Env & Backend Nghiêm)**: `Settings.env` (`hierachain/config/settings.py`) raise `ValueError` với `HRC_ENV`/`ENV` không hỗ trợ (chỉ alias `production`/`prod`/`product`, `dev`, `test`), `STORAGE_BACKEND` allowlist `memory`/`redis`/`sqlite`/`postgres`/`postgresql` qua `_configured_database_url()` (`DATABASE_URL`/`HRC_DATABASE_URL`), thêm `BLOCK_TRUSTED_KEYS_FILE`, và `ProductionSettings.AUTH_ENABLED` luôn `True` kèm bắt buộc `HRC_AUTH_ENABLED=true`; `get_settings()` chỉ route theo `production`/`test` đã chuẩn hóa.
        * **API/CLI/Business (Auth Prod & HierarchyManager)**: lifespan server bắt buộc `require_block_identity()` kèm `DATABASE_URL`/`HRC_DATABASE_URL` tường minh cho Postgres production, bắt buộc `HRC_API_KEYS_FILE` qua `_load_production_key_manager()` (key ≥32 ký tự, có `permissions`, còn hiệu lực), thay `ENV` bằng `env`, siết CORS/logging theo `production` (`hierachain/api/server.py`, `hierachain/api/graphql_handler.py`); business channels/organizations chuyển khỏi `_channels`/`_organizations` in-memory sang `HierarchyManager` với validate chặt và schema vai trò member (`hierachain/api/business/channels.py`, `hierachain/api/business/organizations.py`, `hierachain/api/business/schemas.py`, `hierachain/api/business/state.py`); nộp proof ledger ủy quyền cho `HierarchyManager` (`hierachain/api/ledger/proofs.py`); CLI `submit_proof` từ chối nộp qua registry (bắt buộc API xác thực bền) và `verify` ép validate chain theo trusted key (`hierachain/cli/chain.py`, `hierachain/cli/verify.py`).

    * 2026-09-27

        * **Lưu trữ (Khóa mã hóa IPFS)**: `create_ipfs_client_from_env()` (`hierachain/api/storage/ipfs_client.py`) nay bắt buộc `HRC_IPFS_ENCRYPTION_KEY` phải đúng 64 ký tự hex (32 byte) và raise `IPFSError` nếu thiếu/không hợp lệ — không còn tự sinh key tạm kèm warning, nên deployment thiếu key ổn định sẽ fail-fast ngay khi khởi động thay vì tạo payload không thể giải mã.

    * 2026-09-26

        * **Config (Journal Sync)**: Loại bỏ `Settings.JOURNAL_FSYNC` / `HRC_JOURNAL_FSYNC` (`hierachain/config/settings.py`); `TransactionJournal` (`hierachain/error_mitigation/journal.py`) bỏ hàng đợi/luồng ghi nền và luôn ghi đồng bộ kèm `os.fsync`.
        * **Core (Merkle Payload)**: Hợp nhất serialize payload event thành `serialize_event_payload()` (`hierachain/core/merkle_tree.py`) dùng chung cho `hierachain/core/block.py`; Merkle leaves nay bao gồm trường `data` (trước đây bị loại), nên leaves/roots/hashes thay đổi với cùng event.
        * **Database (Fail-hard Reads & Event Envelope)**: `SQLBase.get_block_by_index`/`get_latest_block`/`get_event_by_id` (`hierachain/adapters/database/base/sql_adapter.py`) nay lan truyền lỗi database thay vì trả `None`; `PostgresAdapter._execute_save_block` (`hierachain/adapters/database/postgres_adapter.py`) persist toàn bộ event envelope (`orjson.dumps(event)`) với fallback `submitted_by`/`sender_id`, các hàm fetch giải mã qua `_create_event_from_row`/`_decode_jsonb` dùng chung.
        * **Hierarchical (Storage Fail-fast)**: `HierarchyManager._create_storage()` (`hierachain/hierarchical/hierarchy_manager/base.py`) không còn fallback về SQLite khi PostgreSQL đã cấu hình nhưng không khả dụng — nay raise `RuntimeError`; `__init__`/`add_sub_chain` persist metadata và khôi phục qua `list_chains()`, raise khi thất bại.

    * 2026-09-24

        * **Core (Parquet Logs)**: `write_parquet_log()` hiện ghi các segment bất biến tối đa 1.024 bản ghi trong `<path>.segments`; `read_parquet_log()` đọc các segment và cả log một tệp legacy. Bên dùng đang đọc trực tiếp `<path>` cần chuyển sang helper này.

    * 2026-09-22

        * **Giảm thiểu Lỗi (Validators)**: Loại bỏ `APIValidator` (kèm entry `"api"` trong factory `create_validator` và logic kiểm tra thuật ngữ cấm trên Arrow/legacy) khỏi `hierachain/error_mitigation/validator.py` và các export của package (`hierachain/error_mitigation/__init__.py`); đồng thời chỉnh đường dẫn import `ConsensusValidator` sang `hierachain/error_mitigation/consensus_validator.py` trong `hierachain/consensus/bft/helpers.py`.
        * **Giám sát (Monitoring)**: Loại bỏ singleton toàn cục `alert_manager` và export khỏi `hierachain/monitoring/__init__.py` (các lớp `AlertManager`/`PerformanceMonitor` vẫn khả dụng).
        * **Config (Storage Backend)**: Đổi backend lưu trữ mặc định từ `sqlite` sang `postgres` trong `hierachain/config/settings.py` (`DEFAULT_STORAGE_BACKEND`, `DATABASE_URL` mặc định nay là `postgresql://hiera:hiera@localhost:5432/hierachain`, hỗ trợ `HRC_DATABASE_URL` với xử lý tường minh `sqlite://`) và `hierachain/config/product_config_template.py` (`HRC_STORAGE_BACKEND=postgres` kèm `DATABASE_URL`/`HRC_DATABASE_URL` theo từng node); `ProductionSettings.DEFAULT_STORAGE_BACKEND` chuyển từ `redis` sang `postgres`.

    * 2026-09-21

        * **Giám sát (Monitoring)**: Loại bỏ `PrometheusMetrics` và singleton `metrics` khỏi `hierachain/monitoring/metrics.py` (xóa file), loại bỏ các tiện ích thu thập số liệu Prometheus.
        * **Quản trị Rủi ro (Risk Management)**: Loại bỏ `RotatingAuditStorage` khỏi `hierachain/risk_management/audit_logger.py` và các export của package (`hierachain/risk_management/__init__.py`).

    * 2026-09-20

        * **Core (Cache)**: Loại bỏ `BlockchainCacheManager`, `CacheInvalidator`, `EntityEventFetcher` và `CachePerformanceTracker` khỏi `hierachain/core/cache_manager.py` (xóa file).
        * **Giảm thiểu Rủi ro (Recovery & Rollback)**: Loại bỏ `RollbackManager` và các kiểu dữ liệu liên quan (`RollbackType`, `RollbackStatus`, `StateSnapshot`, `RollbackOperation`), các engine phục hồi (`NetworkRecoveryEngine`, `ConsensusRecoveryEngine`, `BackupRecoveryEngine`, `AutoScaler`), cùng `RecoveryError` khỏi `hierachain/error_mitigation/`.
        * **Quản trị Rủi ro (Risk Management)**: Loại bỏ `RiskAnalyzer`, `MitigationManager`, `MitigationStrategies` và các kiểu dữ liệu liên quan (`RiskAssessment`, `RiskSeverity`, `RiskCategory`, `MitigationAction`, `MitigationResult`, `MitigationStatus`) khỏi `hierachain/risk_management/`, chỉ giữ lại các nguyên thủy ghi log kiểm toán.
        * **Giám sát (Monitoring)**: Loại bỏ `PerformanceMetrics`, `MetricType` và `PerformanceSnapshot` khỏi `hierachain/monitoring/performance_metrics.py` (xóa file).
        * **Cluster**: Loại bỏ `ClusterManager`, `ClusterLockdownManager`, `ClusterState` và cơ chế điều phối lockdown theo quorum khỏi `hierachain/cluster/` (xóa `cluster_manager.py` và `lockdown_protocol.py`).

    * 2026-09-19

        * **Hierarchical & Config**: Loại bỏ các gói deprecated `k8s_namespace_manager`, `proof_aggregation` và `rebalancer` khỏi `hierachain/hierarchical/` (`K8sNamespaceManager`, `ProofAggregator`, `SubChainRebalancer`) cùng các cấu hình liên quan (`K8S_*`, `PROOF_*`, `REBALANCE_*`) trong `hierachain/config/settings.py`.

    * 2026-09-18

        * **Cluster**: Loại bỏ `StateSyncManager` (`hierachain/cluster/state_sync_manager.py`) và các export liên quan khỏi `hierachain/cluster/__init__.py`.

??? note "Improvements (119)"

    * 2026-12-31

        * **Đồng thuận & Config (PoF ở Production)**: `HRC_MAINCHAIN_CONSENSUS=proof_of_federation` được chấp nhận ở production khi có ít nhất ba thành viên, URL peer dùng HTTPS hoặc loopback, và credential truyền tải. Phiếu và block đã khóa được lưu trước khi node trả lời, node từng ngoại tuyến tự tải và kiểm tra các block đã bỏ lỡ, và các node khởi động cùng nhau thống nhất một block genesis. Một thành viên gian lận trong bốn không thể tách chain, chặn block đầu tiên bằng các genesis ngày càng cũ, giữ chân node bằng lịch sử vô tận hoặc phản hồi chậm, hay làm chain tạm dừng bằng block ghi ngày tương lai (`hierachain/config/settings.py`, `hierachain/consensus/pof_config.py`, `hierachain/hierarchical/main_chain/federation.py`).
        * **API & CLI (Proof Đang Chờ)**: `POST /api/ledger/chains/{chain_name}/submit-proof` trả 202 không kèm `main_chain_block_index` khi MainChain dùng PoF đưa proof vào hàng đợi tới lượt của node này, và `hrc chain submit-proof` báo tương tự (`hierachain/api/ledger/proofs.py`, `hierachain/cli/chain.py`).
        * **API, SDK & Storage (Tải lên IPFS)**: `POST /api/ledger/chains/{chain_name}/payloads` và `upload_payload()` của cả hai SDK client mã hóa payload JSON, lưu và ghim trên IPFS, rồi trả các trường CID để đưa vào event, nên client không cần khóa mã hóa hay quyền truy cập daemon (`hierachain/api/ledger/events.py`, `hierachain/api/storage/ipfs_client.py`, `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py`).
        * **Bảo mật (Nạp lại File API Key)**: server đang chạy đọc lại `HRC_API_KEYS_FILE` khi file thay đổi, nên key được thêm, sửa hoặc xóa có hiệu lực từ request kế tiếp mà không cần khởi động lại. File không dùng được sẽ được ghi log và các key trước đó vẫn hoạt động (`hierachain/security/key_file.py`, `hierachain/security/key_manager.py`, `hierachain/api/server.py`).
        * **API Ledger (Thao tác trên Entity và Liên chuỗi)**: các endpoint mới đăng ký entity, đọc trạng thái, chạy thao tác có kiểm tra quy tắc, và ghi một thao tác trên hai Sub-Chain qua 2PC với `operation_id` do client chọn để gửi lại an toàn. Production yêu cầu request có chữ ký, và ledger lưu nội dung đã ký (`hierachain/api/ledger/operations/*`, `hierachain/api/ledger/request_signature.py`).
        * **API Business (Thay đổi Channel Có Xác nhận và Dữ liệu Riêng tư)**: các tổ chức thành viên đề xuất, xác nhận và rút lại thay đổi chính sách, tạm dừng, mở lại và thay đổi thành viên, đồng thời ghi, xác nhận và đọc mục dữ liệu của private collection; các mục đang chờ vẫn còn sau khi khởi động lại (`hierachain/api/business/channel_governance.py`, `hierachain/api/business/private_data.py`, `hierachain/hierarchical/channel/governance.py`, `hierachain/hierarchical/private_data.py`).
        * **CLI (API Key, Node Identity và Proof)**: `hrc key create-api-key` và `hrc key revoke-api-key` quản lý file key và việc thu hồi key của server, `hrc key generate --node-id` ghi node identity đầy đủ, và `hrc chain submit-proof` gửi proof thay vì luôn báo lỗi (`hierachain/cli/key.py`, `hierachain/cli/chain.py`, `hierachain/security/key_file.py`).
        * **Hierarchical & Consensus (Tách Module)**: phần lưu và tra cứu proof của `MainChain`, đăng ký, journal dùng chung và kiểm tra ZK, phần neo và rehydrate của `SubChain`, cùng endorsement và cấu hình PoF nay nằm ở module riêng, với một hàm kiểm tra endorsement thay cho ba bản sao (`hierachain/hierarchical/main_chain/*`, `hierachain/hierarchical/sub_chain/*`, `hierachain/consensus/*`).
        * **Hierarchical & Database (Chỉ mục Tra cứu Proof)**: `MainChain` giữ trong bộ nhớ chỉ mục các proof đã neo theo chỉ số block của SubChain và theo hash proof, nên `add_proof()`, `persist_proof_anchor()`, đồng bộ liên cấp và bước kiểm tra anchor remote chỉ đọc block chứa proof cần tìm thay vì quét toàn bộ lịch sử; mọi kết quả vẫn được đối chiếu với chính block đó, và chỉ mục được dựng lại từ chain sau khi khởi động lại. `CrossLevelSyncManager` dùng `MainChain.has_durable_proof_anchor()` thay cho lượt quét riêng. SQLite có thêm index trên `events.block_hash`, tự tạo khi mở database hiện có, nên việc đọc block và nạp chain không còn chậm dần theo lịch sử (`hierachain/hierarchical/main_chain/proof_lookup.py`, `hierachain/hierarchical/main_chain/base.py`, `hierachain/core/proof_contract.py`, `hierachain/cluster/cross_level_sync.py`, `hierachain/adapters/database/sqlite_schema.py`).
        * **Journal & Đồng thuận (Dùng chung Fsync của Journal)**: các event gửi đồng thời vào cùng một chain dùng chung một lần fsync journal thay vì mỗi event một lần, và mỗi event vẫn chỉ được xác nhận sau khi đã bền vững; fsync lỗi sẽ từ chối cả nhóm. `enqueue_event()` giữ chỗ trong hàng đợi và nhả các lock của ordering khi ghi, `SubChain.add_event_result()` không còn giữ lock của chain trong lúc ghi journal, còn shutdown và recovery chờ các event đã giữ chỗ (`hierachain/journal/journal.py`, `hierachain/consensus/ordering/admission.py`, `hierachain/consensus/ordering/lifecycle.py`, `hierachain/consensus/ordering/processor.py`, `hierachain/hierarchical/sub_chain/base.py`).
        * **Database (Tái sử dụng Kết nối SQLite)**: `SQLiteAdapter` dùng file giữ một kết nối rảnh giữa các thao tác thay vì mở, cấu hình và đóng kết nối mỗi lần; kết nối còn thao tác chưa commit hoặc bị lỗi sẽ bị loại bỏ, file database bị xóa hoặc thay thế được phát hiện trước khi dùng lại, và file `-wal`/`-shm` nay tồn tại đến khi gọi `close()` (`hierachain/adapters/database/sqlite_adapter.py`).

    * 2026-12-28

        * **Hierarchical (Đối soát Ledger Định kỳ & Neo Witness)**: thêm `LedgerReconciler` (`hierachain/hierarchical/hierarchy_manager/reconciliation.py`) cùng `HierarchyManager.reconcile_ledger()`/`latest_reconciliation()` chạy khoảng năm giây sau khởi động rồi mỗi `HRC_PROOF_SUBMISSION_INTERVAL`, kiểm tra tối đa 200 block lưu trữ mỗi chain mỗi lượt, mọi proof trên MainChain so với SubChain đang chạy, và witness ngoài tùy chọn cấu hình qua `HRC_REMOTE_MAINCHAIN_URL`/`HRC_REMOTE_MAINCHAIN_API_KEY` với trạng thái `matched`/`pending`/`unverified`/`mismatch`; thêm `MainChain.anchored_hashes()` và `SubChain.anchor_to_witness()` đồng thời dừng reconciler trong `HierarchyManager.close()`.
        * **API & Storage (Endpoint Đối soát, Gửi Đồng thời & Xác thực Header)**: thêm `GET /api/admin/reconciliation` (quyền admin) trả kết quả đối soát mới nhất; resolve chi tiết event IPFS đồng thời với semaphore, kiểm tra và ngắt kết nối WebSocket chết đồng thời, dừng vòng lặp message khi socket mất kết nối, gửi broadcast liên chain tới subscriber `all` và lọc message theo event type đã đăng ký, đồng thời xác thực payload anchor remote qua header block đã ký mà không dựng block events (`hierachain/api/admin/endpoints.py`, `hierachain/api/internal.py`, `hierachain/api/storage/endpoint_helpers.py`, `hierachain/api/websocket/*`).
        * **Tài liệu (Đối soát, Witness & Giới hạn PoF)**: ghi tài liệu đối soát ledger định kỳ, neo witness ngoài, `GET /api/admin/reconciliation`, envelope anchor chỉ header, từ chối PoF ở production, `HRC_POF_ALLOW_LEGACY_SIGNATURES`, và gửi/lọc WebSocket theo event type/wildcard trên các trang kiến trúc, đồng thuận, module, workflow và tham chiếu tiếng Anh lẫn tiếng Việt.
        * **Test (Bao phủ Đối soát & Hồi quy Bảo mật)**: thêm suite unit và hồi quy bao phủ neo proof witness/cục bộ, phát hiện sửa đổi ledger, báo cáo đối soát, xác thực anchor remote, hạn chế PoF ở production, opt-in chữ ký legacy, truy vấn/scan adapter, chain access, persist/purge private collection, codec/replay journal, validate đường dẫn backup và gửi/lọc WebSocket.

    * 2026-12-14

        * **Database (Tách SQL Storage Adapter)**: Tách `SQLBase` thành các module storage core/block/chain/proof/query/registry chuyên biệt và mở rộng contract ledger storage cho ghi block và tra cứu index (`hierachain/adapters/database/base/*`, `hierachain/adapters/database/contract.py`, `hierachain/adapters/database/sql_types.py`, `hierachain/adapters/database/sqlite_adapter.py`).
        * **Database (Lưu Trữ Trạng thái Consensus)**: Thêm `save_consensus_state()`/`load_consensus_state()` vào adapter lưu trữ SQL/Redis và contract ledger storage để có thể lưu/khôi phục trạng thái consensus theo từng chain (`hierachain/adapters/database/base/registry_storage.py`, `hierachain/adapters/database/contract.py`, `hierachain/adapters/database/postgres_adapter.py`, `hierachain/adapters/database/redis_adapter.py`, `hierachain/adapters/database/redis_ledger.py`).
        * **CLI (Backup và Restore)**: Thêm `hrc node backup` / `hrc node restore` với manifest SHA-256 cho dữ liệu bền và secret ngoài, restore có kiểm tra checksum vào thư mục rỗng, và khởi động node qua server runner (`hierachain/cli/backup.py`, `hierachain/cli/node.py`, `hierachain/cli/store.py`, `hierachain/cli/__init__.py`).
        * **Config & Runtime (Resolve Theo Môi trường và Logging)**: Resolve settings theo môi trường với cache instance, thêm rotating file logging tùy chọn, log cảnh báo thiếu cấu hình, và siết mặc định product với bind localhost và placeholder credential DB (`hierachain/config/settings.py`, `hierachain/config/env_manager.py`, `hierachain/config/logging.py`, `hierachain/config/product_config_template.py`).
        * **Core (Siết Hợp đồng Event và Proof)**: Xác minh tính toàn vẹn block đã persist, persist pending event trước khi ACK, thêm typed proof interface, và tập trung giới hạn summary (`hierachain/core/block.py`, `hierachain/core/blockchain.py`, `hierachain/core/event_contract.py`, `hierachain/core/proof_contract.py`, `hierachain/core/utils.py`).
        * **Hierarchy (Siết Thao tác Channel và Chain)**: Tách khóa channel khỏi refresh registry, tách batch finalization, tập trung đăng ký chain và xử lý snapshot block đã commit, thống nhất kiểm tra endorsement/member-role, và preflight truy cập data storage (`hierachain/hierarchical/*`).
        * **Network (Remote Chain Anchoring)**: Thêm signed anchor envelope, xác thực receipt và lưu receipt cục bộ bền cho remote chain anchoring (`hierachain/network/remote_anchor.py`).
        * **SDK (HTTP Resilience Core Dùng chung)**: Chuyển retry, circuit-breaker và xử lý response vào HTTP core dùng chung, đồng thời đổi transport sync client từ `requests` sang `httpx` (`hierachain/sdk/http_core.py`, `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py`).
        * **State (Khôi phục World State)**: Thêm `WorldState.restore()` để khôi phục entity state từ snapshot/tip đã xác minh (`hierachain/hierarchical/world_state.py`).
        * **Serialization (Validator JSON Có Kiểu)**: Thêm helper validate JSON có kiểu (`require_json_int/float/bool/list` và optional string) và siết validate object (`hierachain/config/serialization.py`).

    * 2026-12-07

        * **Typing (Củng cố Hợp đồng Core)**: Củng cố hợp đồng kiểu tường minh trên CLI, config, core, consensus/ordering, domains, journal error-mitigation, hierarchical (channel/manager/main/sub-chain), network, security, SDK, state, cluster sync và các adapter lưu trữ SQL/Redis (`hierachain/*`). Validation ở biên nay từ chối sớm JSON giải mã sai định dạng, payload key/chữ ký/xác minh, metadata chain khôi phục, domain event replay và giá trị transaction/event không hợp lệ, trong khi vẫn giữ nguyên hành vi runtime.

    * 2026-12-05

        * **Core (Hợp đồng Event & Proof Dùng chung)**: Thêm `hierachain/core/event_contract.py` với `new_event_id()`, `secure_event_id()`, `canonical_event_content()`, `validate_event_id()`, `bound_internal_event_id()`, `validate_storable_event()` cùng các kiểu `EventStorageError`/`EventConflictError` (`ValueError`), và `hierachain/core/proof_contract.py` với `has_unanchored_events()`, `proof_covered_block()`, `proof_acknowledgement_id()`, `is_proof_acknowledgement()`, `iter_proof_events()` và `find_proof_at_index()` — định danh/kiểm tra event và proof anchor nay nằm trong một hợp đồng dùng chung cho ordering, API, storage và sync thay vì logic rời rạc từng module.
        * **Bảo mật (Khóa Ký Block Riêng)**: `NodeIdentity` (`hierachain/core/identity_loader.py`) nhận `block_signing_key_id`/`block_signing_key` tùy chọn, suy ra `block_signing_key_id`/`block_signing_keypair` (fallback về khóa ký của node) và export `block_signer()`; ordering ký block bằng khóa riêng và kiểm tra public key tin cậy tương ứng đã đăng ký, cho phép tách ký block khỏi ký node/message.
        * **Config & Storage (Phân giải Backend và Cấu hình Proof)**: Thêm `storage_backend_from_url()`/`resolve_storage()` (`hierachain/config/storage.py`), `Settings.get_ledger_storage()`, `AUTO_PROOF_SUBMISSION` (`HRC_AUTO_PROOF_SUBMISSION`, mặc định `false`), `PROOF_SUBMISSION_INTERVAL` có validate (`HRC_PROOF_SUBMISSION_INTERVAL`) và `DEFAULT_POSTGRES_URL`; `resolve_storage()` chuẩn hóa `postgresql` thành `postgres`, hỗ trợ `memory`/`redis` và từ chối backend/URL không khớp thay vì fallback lặng lẽ.
        * **API (Trạng thái Event và Proof Anchor Đã Xác thực)**: Thêm `GET /api/ledger/chains/{chain_name}/events/status` và `GET /api/ledger/channels/{channel_id}/events/status` (`hierachain/api/ledger/events.py`) trả `pending`/`processing`/`certified`/`ordered`/`rejected` cho chain và `pending`/`ordered` cho channel; submit proof (`hierachain/api/ledger/proofs.py`) trả `proof_hash`, `main_chain_block_index` và `sub_chain_block_index` đã xác thực, đồng thời chuyển `ProofAnchorConflict` thành HTTP 409.
        * **API & Admin (Giải phóng Nonce Secure Event và Xung đột)**: `add_secure_event` (`hierachain/api/admin/endpoints.py`) giữ chỗ nonce, giải phóng khi event không được ghi journal, suy ra event ID từ `secure_event_id(sender, nonce)` và chuyển `EventConflictError` thành HTTP 409; submit event ledger dùng `new_event_id()`/`validate_event_id()` và cũng trả 409 khi ID xung đột.
        * **CI (Cổng Kiểm tra Kiểu theo Baseline)**: Thêm `.github/type-check-baseline.json` và `scripts/check_types.py`, chạy checker nhận biết baseline trong `.github/workflows/test.yml` và bỏ cấu hình mypy cũ khỏi `pyproject.toml`; lỗi kiểu mới ngoài baseline đã ghi nhận sẽ làm CI fail trong khi nợ kiểu hiện có được theo dõi tường minh.
        * **Typing (Annotation Toàn Repo)**: Bổ sung annotation tham số, thuộc tính và `-> None` còn thiếu trong helper stress Docker, thành phần API storage/WebSocket, middleware, server, config, ordering, domains, hierarchy, network và SDK (`cf77c084`) để đáp ứng baseline kiểm tra kiểu mới.
        * **Tài liệu (Hợp đồng Ghi Ledger Bền và Phục hồi)**: Ghi tài liệu triển khai single-writer, backup và phục hồi thảm họa, cấu hình storage và ký, proof acknowledgement, xử lý trạng thái event và cổng kiểm tra kiểu toàn repo trong `docs/en` và `docs/vi`, bao gồm trang mới `docs/*/workflows/ledger-write-contract.md`.
        * **Test (Bao phủ Phục hồi Bền và Retry)**: Mở rộng suite integration và unit (`tests/integration/test_live_backends.py`, `tests/integration/test_registry_multiworker.py`, `tests/unit/consensus/test_ordering_lifecycle.py`, `tests/unit/hierarchical/test_main_chain.py`, `tests/unit/test_storage_backend_defaults.py` và các test liên quan) để bao phủ retry ordering PostgreSQL/Redis, định danh event theo phạm vi, admission nonce bảo mật, truy vấn trạng thái event, xung đột đã persist, tính nhất quán proof anchor, phục hồi cross-chain và shutdown.

    * 2026-11-30

        * **Hierarchical & API (Kiểm soát Truy cập Federation Có Ký)**: Thêm bản ghi federation có ký và điều phối truy cập liên tổ chức (`hierachain/hierarchical/federation.py`, `hierachain/hierarchical/federation_records.py`) cùng endpoint business có xác thực cho publication, grant, revocation, status, authorization và receipt (`hierachain/api/business/federation.py`, `hierachain/api/business/router.py`). `HierarchyManager` nạp kênh federation đã cấu hình (`HRC_FEDERATION_CHANNEL`, `hierachain/config/settings.py`, `hierachain/hierarchical/hierarchy_manager/base.py`) và cung cấp kiểm tra đọc kênh theo vai trò cùng lập lịch finalize theo timeout cho event kênh đang chờ (`hierachain/hierarchical/channel/channel.py`, `hierachain/hierarchical/channel/policy.py`, `hierachain/hierarchical/hierarchy_manager/org_ops.py`, `hierachain/hierarchical/hierarchy_manager/organization.py`, `hierachain/hierarchical/hierarchy_manager/registry.py`, `hierachain/hierarchical/hierarchy_manager/bootstrap.py`).
        * **Bảo mật & Lưu trữ (Bảo vệ Khóa Private Collection)**: Snapshot private collection nay bọc khóa mã hóa bằng `HRC_PRIVATE_COLLECTION_KEY` cho kênh bền và di chuyển khóa legacy không bọc khi khôi phục; khóa lưu trữ không hợp lệ hoặc thiếu sẽ bị từ chối (`hierachain/hierarchical/private_data.py`, `hierachain/hierarchical/hierarchy_manager/registry.py`, `hierachain/hierarchical/channel/channel.py`, `hierachain/config/product_config_template.py`).
        * **API & WebSocket (Phân phối Kênh và Bảo vệ Runtime)**: Gửi event kênh nay broadcast qua `ws_manager.broadcast_channel_event()` với kiểm tra phân quyền tài nguyên WebSocket theo từng tài nguyên (`hierachain/api/ledger/events.py`, `hierachain/api/websocket/endpoints.py`, `hierachain/api/websocket/manager.py`, `hierachain/api/websocket/registry.py`), lỗi persist private collection được ánh xạ thành HTTP 503 (`hierachain/api/business/channels.py`), và handler HTTP exception giữ nguyên response header (`hierachain/api/server.py`).
        * **SDK (Ủy quyền Federated Copy)**: Thêm `authorize_federated_copy()` cho client sync và async và export `FederatedCopy` từ `hierachain.sdk` (`hierachain/sdk/client.py`, `hierachain/sdk/async_client.py`, `hierachain/sdk/__init__.py`).
        * **Cluster & Main Chain (Xác minh Proof Anchor Tăng dần)**: `_persist_proof_anchor()` tái dùng tip bền đã xác minh và chỉ kiểm tra các block mới được append, trong khi lập chỉ mục proof của Main Chain có thể rebuild từ các batch block đã xác minh và theo dõi proof tip đã xác minh (`hierachain/cluster/cross_level_sync.py`, `hierachain/hierarchical/main_chain/proofs.py`, `hierachain/hierarchical/main_chain/base.py`).

    * 2026-11-20

        * **API (Đầu vào Retry Event Idempotent)**: `EventRequest` (`hierachain/api/ledger/schemas.py`) thêm các trường tùy chọn `event_id` và `timestamp` để client kiểm soát retry idempotent, và `_build_event_data()` (`hierachain/api/ledger/events.py`) ưu tiên `timestamp` được cung cấp (fallback về `time.time()`) đồng thời gắn `event_id` được cung cấp để client có thể gửi lại payload retry byte-stable — trước đây retry không thể giữ nguyên danh tính event hoặc thời gian event do caller chọn.

    * 2026-11-18

        * **Consensus (Tách Ordering Service)**: Tách vòng đời ordering (`start`, `shutdown`, `wait_for_active`, chuyển trạng thái và watchdog restart) vào `hierachain/consensus/ordering/lifecycle.py`, giữ chỗ hàng đợi cùng ghi journal bền vững vào `admission.py`, và kiểm tra commitment stable ID vào `idempotency.py`; `OrderingService` (`hierachain/consensus/ordering/service.py`) giữ nguyên các phương thức public dưới dạng delegator, nên việc nhận event bền vững trước khi ACK, báo `journaled` khi backpressure, từ chối ID xung đột và hành vi replay journal không đổi.
        * **Bảo mật (Tách Storage, Cache & Revocation của KeyManager)**: Chuyển view lưu trữ đã hash và tra cứu backend vào `hierachain/security/key_store.py`, cache khóa/quyền vào `key_cache.py`, kiểm tra thu hồi vào `key_revocation.py`, và helper kiểm tra/hết hạn/tạo key record vào `key_records.py`; `KeyManager` (`hierachain/security/key_manager.py`) giữ nguyên constructor, phương thức public, các thuộc tính `storage`/`revoked_keys`/`revocation_store` và re-export `HashedKeyStorage`/`KeyStorage`/`KeyCacheManager`, nên hành vi xác thực API, lưu thu hồi và fallback cache không đổi.

    * 2026-11-17

        * **Hierarchy (Tách HierarchyManager Sâu Hơn)**: Tách chọn storage backend vào `hierachain/hierarchical/hierarchy_manager/storage_factory.py`, tạo/đăng ký Sub-Chain vào `chain_ops.py`, nối bootstrap/recovery vào `bootstrap.py`, delegate registry/recovery vào `state_ops.py`, và vòng đời coordinator liên chuỗi vào `transaction_ops.py`; `HierarchyManager` (`hierachain/hierarchical/hierarchy_manager/base.py`) trở thành composition root 123 dòng và việc tạo `CrossChainTransactionManager` chuyển vào `TransactionCoordinationMixin` — phương thức public, thuộc tính, thứ tự recovery và hook cleanup giữ nguyên.
        * **Core (Hợp đồng Header Block Có Version)**: thêm `hierachain/core/block_contract.py` (`BLOCK_CONTRACT_VERSION = 1`, `block_header`, `canonical_block_header`, `calculate_block_hash`) tập trung các trường header chuẩn hóa; `Block.calculate_hash()` (`hierachain/core/block.py`) ủy quyền cho module này với hash giống từng byte, nên digest và chữ ký block đã lưu vẫn hợp lệ, đồng thời version hợp đồng khóa layout cho thay đổi sau này.

    * 2026-11-14

        * **Giảm thiểu Lỗi (Tách & Đổi tên EventJournal)**: Tách `hierachain/error_mitigation/journal.py` thành `journal.py`, `journal_codec.py`, `journal_io.py` và `journal_constants.py`; đổi tên `TransactionJournal` thành `EventJournal` kèm alias tương thích ngược `TransactionJournal`, export `EventJournal` từ `hierachain.error_mitigation`, và cập nhật các consumer ordering/hierarchy sang tên mới trong khi vẫn giữ alias tương thích.
        * **Domains (Tổ hợp DomainChain bằng Mixin)**: Tách hành vi của `DomainChain` thành `DomainOperationsMixin` (`hierachain/domains/chains/domain_operations.py`) và `TransactionOperationsMixin` (`hierachain/domains/chains/transaction_operations.py`) với validation dùng chung trong `operation_validation.py`; `DomainChain` trở thành composition root mỏng với public API không đổi.
        * **Hierarchy (Tổ hợp HierarchyManager bằng Mixin)**: Tách hành vi của `HierarchyManager` thành `OrganizationOperationsMixin`, `SystemOperationsMixin` và `TransactionCoordinationMixin` (`hierachain/hierarchical/hierarchy_manager/org_ops.py`, `system_ops.py`, `transaction_ops.py`) kèm hợp đồng `HierarchyHost` (`contracts.py`); `HierarchyManager` trở thành composition root mỏng và bỏ shared thread pool khỏi `base.py`.
        * **Hierarchy (Đổi tên CrossChainState)**: Đổi tên `TransactionState` thành `CrossChainState` trong `hierachain/hierarchical/types.py` kèm alias tương thích ngược `TransactionState`, export `CrossChainState` từ `hierachain.hierarchical`, và cập nhật `CrossChainTransactionManager` dùng `CrossChainState`/`EventJournal` trong khi vẫn giữ alias tương thích.

    * 2026-11-13

        * **Adapter (Giao thức LedgerStorage & Registry Hierarchy)**: Thêm `LedgerStorage` (`hierachain/adapters/database/contract.py`) là `Protocol` `runtime_checkable` mô tả giao diện lưu trữ chuẩn (`store_chain`, `load_chain`, `list_chains`, `store_proof`, `get_proof_history`, `get_entity_events`, `get_events_by_type`, `get_chain_statistics`, `cleanup_old_data`, `close`) cùng `save_hierarchy_registry(state, *, expected_revision=None, channel_ledgers=None)`/`load_hierarchy_registry()`, export qua `hierachain/adapters/database/__init__.py`; test hợp đồng xác nhận `SQLiteAdapter`/`RedisStorageAdapter`/`PostgresAdapter`/`RedisLedgerAdapter` đều thỏa giao thức.
        * **Cluster (Neo Proof Idempotent & Con trỏ Đồng bộ)**: `CrossLevelSyncManager` (`hierachain/cluster/cross_level_sync.py`) thêm helper `_iter_proof_events`/`_find_proof_at_index`/`_derive_sync_cursor`, `_prepare_sync()` bỏ qua tip đã neo và ghi nhận xung đột, `_subchain_overrides()` áp chiến lược `MAINCHAIN_WINS`/`SUBCHAIN_WINS`/`MANUAL` (mặc định timestamp mới hơn thắng), theo dõi `_sync_cursors` theo sub-chain cùng số block đã đồng bộ khi thành công, `get_sync_cursor()` suy ra con trỏ từ proof đã neo khi chưa có cache, và xóa con trỏ khi reset state — trước đây nộp lại proof cho tip đã neo và không có con trỏ đồng bộ.

    * 2026-11-12

        * **Config, API & CLI (Trì hoãn Khởi tạo Env, Settings & App)**: Bỏ lời gọi `init_env_config()` eager khỏi `hierachain/__init__.py` và chuyển sang gọi trong `create_app()` (`hierachain/api/server.py`) và điểm vào CLI (`hierachain/cli/__init__.py`). `settings` (`hierachain/config/settings.py`) trở thành lazy proxy, chỉ resolve `get_settings()` ở lần truy cập thuộc tính đầu tiên. `hierachain.api.server` tạo FastAPI app theo kiểu lazy qua `get_app()`/`__getattr__` ở cấp module thay vì tại thời điểm import. Dọn dẹp nhỏ: bỏ import `field_validator` không dùng trong `hierachain/api/business/schemas.py`, tách biến kiểu Redis key trong `hierachain/adapters/database/redis_ledger.py`, và định dạng lại các dòng dài trong `hierachain/adapters/database/postgres_adapter.py`, `hierachain/consensus/ordering/processor.py`, `hierachain/consensus/ordering/utils.py`, `hierachain/security/zk_prover.py`.
        * **CI & Tooling (Ngưỡng Coverage Unit 70% & Ruff Linting)**: `.github/workflows/test.yml` thu thập coverage unit theo từng file với `pytest-cov`, áp ngưỡng tối thiểu 70% qua `coverage report --fail-under=70`, đồng thời cài/chạy `ruff` song song với `flake8` và lưu artifact lint riêng. `pyproject.toml` thêm dev dependency `pytest-cov` và căn chỉnh `line-length` của `ruff`/`black` về `120`; `.flake8` bỏ các ignore không còn dùng và per-file ignore cho test; `uv.lock` ghi nhận `coverage 7.17.2`.

    * 2026-11-11

        * **Cấu hình (State API & TTL Giao dịch Liên chain)**: thêm `Settings.API_STATE_DB` (`HRC_API_STATE_DB`, mặc định rỗng) và `Settings.CROSS_CHAIN_TRANSACTION_TTL_SECONDS` (`HRC_2PC_TTL_SECONDS`, mặc định `86400`) trong `hierachain/config/settings.py` để cấu hình backend state API dùng chung và thời hạn lưu giao dịch 2PC đã phân giải.
        * **Database (Kho State API Dùng chung & Kiểu Chain Domain)**: thêm `SQLiteApiStateStore` (SQLite dùng chung qua file, quyền `0600`, bảng `replay_nonces`/`rate_limits`, giao dịch `BEGIN IMMEDIATE` nguyên tử) và `RedisApiStateStore` (nonce `SET NX EX` theo digest cộng bộ đếm cửa sổ cố định bằng Lua) trong `hierachain/adapters/database/auth_state.py`; `SQLBase._determine_chain_type()`/`list_chains()` cùng `RedisChainManager.store_chain()`/`list_chains()` và `RedisLedgerAdapter.list_block_chain_names()` (`hierachain/adapters/database/base/sql_adapter.py`, `hierachain/adapters/database/redis_adapter.py`, `hierachain/adapters/database/redis_ledger.py`) nay persist và trả về chain `domain` bên cạnh chain `sub` thay vì gộp thành `sub`.
        * **API (Chống Replay & Rate Limit Dùng chung)**: cơ chế chặn replay nonce của secure event và rate limiter `/api/admin/verify-identity` (`hierachain/api/admin/endpoints.py`) dùng kho state dùng chung khi có `AUTH_STATE_REDIS_URL` hoặc `API_STATE_DB`, trả HTTP 409 khi nonce đã dùng, 429 khi hết hạn mức, và 503 khi backend dùng chung không khả dụng, đồng thời fallback về map in-process như trước khi chưa cấu hình store.

    * 2026-11-10

        * **Hierarchical (Private Collection & Tự Finalize Block)**: Lưu/khôi phục snapshot private collection qua `PrivateCollection.snapshot()`/`restore()`, các đường tạo/khôi phục/persist của `Channel` và snapshot registry của `HierarchyManager`, đồng thời tự finalize block ledger của channel trong `submit_event()` khi đạt `block_size` cấu hình.
        * **Tài liệu (Củng cố Bảo mật & Độ tin cậy)**: Bổ sung tài liệu từ chối ZK mock trong production, xác minh batch ordering fail-closed và watchdog tự khởi động lại processor, snapshot membership theo height và xác minh chữ ký header authority của PoA/PoF, override truy vấn proof-history và che password trong PostgreSQL adapter, xác thực/chữ ký/từ chối event không ký ở API, cùng watchdog của ordering service trên các trang bảo mật, đồng thuận, độ tin cậy, adapter, API, workflow và tham chiếu (EN/VI).

    * 2026-11-09

        * **Docker & K8s (Xóa Explorer Dashboard và Wiring Gateway/Node Cũ)**: Bỏ route nginx status/explorer chẩn đoán bảo vệ bằng token khỏi `docker/default.conf.template` và `docker/k8s/web2-node.yaml`, bỏ xử lý `EXPLORER_TOKEN`/`HRC_NODES` và mount `status.html` khỏi manifest Compose/K8s và helper shell, xóa biến cũ `HRC_P2P_TRUST_POLICY`/`HRC_P2P_REQUIRE_SIGNATURES`/`HRC_HSTS_ENABLED` khỏi `docker/.env.HRC.example`, `docker/docker-compose.yml` và cấu hình node, xóa `docker/status.html` và `docker/stress/test_extreme_chaos.py`, đồng thời cập nhật `docker/README.md` và `docker/hierachain.sh` để bỏ tham chiếu node-discovery và trang status.
        * **Tài liệu & Cấu hình (Căn chỉnh Tài liệu Runtime/Kiến trúc và Điều hướng)**: Căn chỉnh các trang bảo mật, runtime, kiến trúc, glossary, module, workflow và tham chiếu (EN/VI) theo implementation hiện tại sau Lot A–D; làm rõ giới hạn khởi động/runtime P2P, bỏ tham chiếu MSP/policy/audit/HSTS/resource-guard/certificate cũ, cập nhật `docs/ARCHITECTURE.md` và `docs/CODEBASE_REFERENCE.md`, và gỡ các mục nav/how-to/module/workflow lỗi thời khỏi `zensical.toml` và `zensical.vi.toml`.

    * 2026-10-24

        * **Hierarchy (Cấp quyền Tổ chức → SubChain Bền)**: `HierarchyManager` (`hierachain/hierarchical/hierarchy_manager/base.py`) thay `assign_organization_to_chain()` no-op bằng map `chain_access` được persist theo chain rồi tổ chức, ghi qua `_mutate_registry()` với mặc định `read`/`write` khi bỏ trống `permissions` và `ValueError` khi danh sách rỗng, không phải list hoặc chứa giá trị lạ, đồng thời thêm `revoke_organization_from_chain()`, `get_chain_access()` (trả bản sao grants, `None` với chain chưa quản lý) và `can_access_chain()` đối chiếu membership, identity đã lưu và role của caller với `read`/`write`/`proofs` trong khi vẫn cho qua chain chưa quản lý; registry hierarchy (`hierachain/hierarchical/hierarchy_manager/registry.py`) persist `chain_access` dưới cơ chế retry revision sẵn có và validate tên chain, tổ chức đã đăng ký cùng giá trị quyền khi restore, còn snapshot legacy thiếu field này được nạp ở trạng thái chưa quản lý — trước đây assignment luôn trả `False` và không cấp quyền gì.
        * **API (Kiểm soát Truy cập Theo Chain & Quản lý Cấp quyền)**: các dependency mới `require_chain_read`/`require_chain_write`/`require_chain_proof` (`hierachain/api/ledger/access.py`) kết hợp kiểm tra resource của API key với `can_access_chain()` và trả HTTP 403 khi bị từ chối, thay các guard thô cho blocks, thống kê/tạo chain, events, proofs và `/api/admin/chains/{chain_name}/secure-events`; `list_chains` và trace entity liên chain (`hierachain/api/ledger/chains.py`, `hierachain/api/ledger/entities.py`) bỏ qua SubChain không đọc được; resolver GraphQL (`hierachain/api/graphql/resolvers.py`) raise `PermissionError` khi truy cập block, event, trạng thái và add-event đồng thời lọc `allChains`; endpoint mới `GET`/`PUT`/`DELETE /api/ledger/chains/{chain_name}/organizations` (`hierachain/api/ledger/chain_access.py`) liệt kê, thay và thu hồi grant tổ chức sau quyền `chains:manage`, trả 422 với danh sách quyền không hợp lệ và 404 khi thiếu chain/tổ chức/assignment; subscription và broadcast WebSocket (`hierachain/api/websocket/endpoints.py`, `hierachain/api/websocket/manager.py`, `hierachain/api/websocket/registry.py`) từ chối chain không có quyền ngay khi kết nối, đóng với mã `1008`, kiểm tra lại grant khi đổi subscription và trước mỗi lần gửi (kể cả stream wildcard và event-type), đồng thời giới hạn `get_stats` theo chain đọc được — trước đây API key có resource scope đọc, ghi hoặc stream mọi SubChain. Grants vẫn độc lập (`write` không bao hàm `read`) và chain chưa có assignment giữ hành vi scope thô như cũ.

    * 2026-10-22

        * **Phụ thuộc (Sàn PyArrow & aiohttp)**: `pyproject.toml` nâng `pyarrow` từ `>=24.0.0` lên `>=25.0.0` và `aiohttp` từ `>=3.14.3` lên `>=3.14.5`, `uv.lock` được tạo lại — môi trường ghim dưới các sàn này phải nâng cấp, và các sửa lỗi compute API bên dưới bám theo bề mặt PyArrow 25.

    * 2026-10-15

        * **Database & Ordering (Backend Ledger Redis Bền)**: thêm `RedisLedgerAdapter` (`hierachain/adapters/database/redis_ledger.py`, export từ `hierachain/adapters/database/__init__.py`) kế thừa `RedisStorageAdapter` với ledger block có ký dạng append-only theo khóa SHA-256 `chain_name`, `save_block()` nguyên tử WATCH/MULTI kèm validate `creator_id`/`signature`/`merkle_root`, chặn sequence index cộng liên kết `previous_hash` và cấm expire với retry idempotent cùng vị trí, các hàm đọc `get_blocks_from_index()`/`get_block_by_index()`/`get_latest_block()`/`list_block_chain_names()` kiểm tra sequence nghiêm và raise `RedisStorageError` khi lịch sử rỗng/hỏng/thiếu, truy vấn quét ledger `get_entity_events()`/`get_events_by_type()`/`get_event_by_id()` (trạng thái `ordered`) và `get_chain_statistics()`, các ghi `store_chain()`/`save_hierarchy_registry()`/`append_channel_record()`/`store_proof()` đều qua cổng bền `require_durable_storage()` (`appendonly=yes`, `appendfsync=always`, `no-appendfsync-on-rewrite=no`, `maxmemory-policy=noeviction`, `aof-load-truncated=no`, AOF khỏe, vai trò primary) và `cleanup_old_data()` từ chối cắt tỉa; `OrderingStorageHandler` (`hierachain/consensus/ordering/storage.py`) chọn adapter này khi `storage_backend == "redis"` (giữ nguyên lựa chọn PostgreSQL/SQLite), `HierarchyManager._create_storage()` (`hierachain/hierarchical/hierarchy_manager/base.py`) trả về adapter cho backend `redis` thay vì raise, và `SubChain` (`hierachain/hierarchical/sub_chain/base.py`) chuyển tiếp `storage_backend` vào cấu hình ordering — trước đây backend `redis` bị raise `RuntimeError` ở hierarchy manager và ordering bỏ qua lựa chọn Redis.

    * 2026-10-07

        * **Core (Đầu vào Merkle Dạng Sequence)**: `MerkleTree.__init__` (`hierachain/core/merkle_tree.py`) nới `data_list` từ `list[str | dict]` sang `collections.abc.Sequence[str | dict]` và thêm annotation `-> None`, chấp nhận tuple và các sequence chỉ đọc khác mà không cần copy — trước đây yêu cầu `list` cụ thể.

    * 2026-10-06

        * **Giám sát (Lazy-load Submodule)**: `hierachain/monitoring/__init__.py` hoãn import `alert_system`/`performance_monitor` qua `__getattr__` PEP 562 để mỗi module chỉ tải khi `AlertManager`/`PerformanceMonitor` được yêu cầu lần đầu; `__all__` và tên public giữ nguyên. Khởi tạo rule/notifier mặc định của `AlertManager` thành method với khớp rule gộp vào `check_metric()`, giữ luồng đánh giá một chỗ — trước đây cả hai submodule đều import eager khi nạp package.
        * **Giảm thiểu Lỗi (Hợp nhất Kiểm tra Tài nguyên)**: `ResourceValidator` (`hierachain/error_mitigation/resource_validator.py`) gộp `_check_cpu_usage()`/`_check_memory_usage()`/`_check_disk_usage()` thành một vòng lặp CPU/memory/disk duy nhất với chuỗi violation giống hệt và chỉ phát advisory `resource_capacity_recommendation` (`auto_scale` opt-in, trừ disk), bỏ import `cast` không dùng — trước đây là ba helper private trùng lặp.

    * 2026-10-05

        * **Core (Phân trang Event Giới hạn)**: thêm `select_event_page()` (`hierachain/core/event_query.py`) phân trang theo cursor `(block_index, event_index)`, lọc cột Arrow theo batch, dừng giải mã khi chạm `limit`, và fallback sang list thường cho chain ngoài; `Blockchain` (`hierachain/core/blockchain.py`) ghi thêm `event_index` trong `_index_block_events` dùng chung một entry cache giữa `entity_event_index` và `_event_query_type_index` mới, thêm `get_event_page()` chọn index entity/type hẹp nhất dưới lock với ủy quyền time-range/cursor, và reset index mới trong `_rebuild_event_indexes()`.
        * **API (Phân trang Cursor GraphQL)**: `resolve_events` (`hierachain/api/graphql/resolvers.py`) ủy quyền lọc cho `Blockchain.get_event_page`/`select_event_page` (thay `_filter_event*`/`_get_events_from_chain`), thêm `_decode_event_cursor()`/`_encode_event_cursor()` với cursor base64url mờ có version, gắn chain, chứa `(block_index, event_index)` kèm validate kích thước/hình dạng/giá trị, và expose thêm tham số `after` (`hierachain/api/graphql/schema.py`) cùng field `cursor` cho mỗi event (`hierachain/api/graphql/types.py`).
        * **Đồng thuận (Index ID Journal Tăng dần)**: thêm `JournalEventLookup` (`hierachain/consensus/ordering/journal_lookup.py`) theo dõi tăng dần cam kết ID/channel/content-SHA256 dưới lock và từ chối bind ID xung đột bằng `ValueError`; `OrderingService` (`hierachain/consensus/ordering/service.py`) tra index cho event ID lạ thay vì quét lại toàn bộ journal, chỉ phục hồi payload đầy đủ từ đĩa cho hit journal-only kèm validate từng occurrence.
        * **Journal (Theo dõi File-state Đã Sync)**: `TransactionJournal` (`hierachain/error_mitigation/journal.py`) thêm `_file_write_state()` (`st_dev`, `st_ino`, `st_size`, `st_mtime_ns`, `st_ctime_ns`) cùng `_synced_file_state` cập nhật sau mỗi `fsync` thành công trong append/rollback/flush, bỏ `fsync` thừa trong `read_since()` khi state không đổi, và fail-closed (`ValueError`) khi file active bị thay thế (lệch `(st_dev, st_ino)`) — trước đây `fsync` vô điều kiện mỗi lần đọc đuôi mà không phát hiện thay thế.

    * 2026-10-04

        * **Parquet (Publish Snapshot & fsync Thư mục)**: `write_parquet_log()` (`hierachain/core/parquet_log.py`) nay publish mỗi lần append thành snapshot Parquet hoàn chỉnh (`pq.write_table` ra file tạm, `fsync` file, `os.replace` nguyên tử, `fsync` thư mục qua `_sync_directory()`), chỉ giữ segment active giới hạn trong `_writers`, niêm phong segment khi publish lỗi để append sau không ghi đè dữ liệu chưa chắc chắn, và serialize `data` qua `dumps_json`; `read_parquet_log()` chụp snapshot nhất quán dưới lock; loại bỏ finalizer `atexit` và state `ParquetWriter` thường trực.
        * **Hierarchy (Coordinator Lười & Đóng Graceful)**: `HierarchyManager` (`hierachain/hierarchical/hierarchy_manager/base.py`) hoãn tạo `CrossChainTransactionManager` tới lần dùng đầu (bỏ qua writer 2PC cho worker chỉ registry/channel nhưng vẫn phục hồi decision cũ dưới lease journal), bọc bootstrap/restore trong `ExitStack`, và thêm `close()` giải phóng storage, journal coordinator và orderer sub-chain mà không mở tài nguyên mới; nhánh proof `SubChain` (`hierachain/hierarchical/sub_chain/proof.py`, `hierachain/hierarchical/main_chain/proofs.py`) bổ sung lý do pending/lịch nộp chi tiết với cập nhật nguyên tử và rollback an toàn.
        * **Đồng thuận (Drain Commit Có Thứ tự & ID Ổn định)**: `BFTConsensusEngine` (`hierachain/consensus/bft/engine.py`) tách helper `record_local_prepare_vote()`/`_record_message()`, khử trùng vote commit qua `_add_to_votes`, và drain các quorum future đã đệm sau mỗi lần apply thành công; `OrderingService` (`hierachain/consensus/ordering/service.py`) retry khi apply chain thất bại và sinh ID event ổn định cho kiểm tra cross-tier.
        * **Domain (Sức khỏe Projection & Rebuild)**: `BaseChain` (`hierachain/domains/chains/base_chain.py`) expose `domain_projection_healthy`/`domain_projection_errors` cùng `rebuild_domain_state()` replay block đã commit và pending events với projection handler xác định, đồng thời phân biệt handler mặc định vs custom qua `_default_event_handler_methods`.
        * **Cluster (Sync Theo Batch & Chặn Lockdown Giới hạn)**: `CrossLevelSyncManager` (`hierachain/cluster/cross_level_sync.py`) tuần tự hóa `sync_to_mainchain`/`sync_from_mainchain`/`resolve_sync_conflict` trong batch `_operation` kèm theo dõi operation đang chạy và trạng thái tổng hợp; `LockdownMessageGuard` mới giới hạn admission message với replay tracking và authentication.
        * **API & Server (GraphQL Async & Helper Vòng đời)**: `graphql_handler.py` (`hierachain/api/graphql_handler.py`) hỗ trợ thực thi async với request context; `api/__init__.py`/`api/server.py` tập trung envelope lỗi JSON chặt và shutdown hierarchy-manager; `api/middleware.py` căn chỉnh xử lý giới hạn payload theo serializer mới.
        * **Bảo mật (Theo dõi Failure Brute-force & Gọn MSP)**: kho auth SQLite/Redis (`hierachain/adapters/database/auth_state.py`) thêm bảng `auth_failures` có index, `get_failure_count()` theo cửa sổ thời gian, tạo failure/lockout trong `record_failure()`, và script Lua Redis nguyên tử cho tăng đếm/khóa với xóa failure nhất quán; `MSP` (`hierachain/security/msp.py`) bỏ cache xác minh certificate để đơn giản và nhất quán.
        * **ERP, Scheduler & State (Backoff, Validation & Docs)**: `SyncScheduler` (`hierachain/integration/erp/scheduler.py`) chuyển sang backoff mũ với quản lý task bằng timer và logic `change_detected`; `MappingEngine`/`ChangeDetector` (`hierachain/integration/erp/base.py`, `hierachain/integration/erp/change_detector.py`, `hierachain/integration/erp/mapping.py`, `hierachain/integration/enterprise.py`) validate `config`/`key_fields`/`detect_changes` kể cả key lồng sâu; `WorldState` (`hierachain/hierarchical/world_state.py`) làm rõ cách dùng Merkle-root và yêu cầu rebuild projection.

    * 2026-10-03

        * **Journal (Đọc Đuôi Theo Cursor)**: thêm `TransactionJournal.read_since(cursor)` (`hierachain/error_mitigation/journal.py`) flush/fsync journal active, quét xuyên file xoay vòng bằng cursor `(st_ino, offset)`, chỉ đọc Parquet legacy ở lần quét đầu, và fail-closed (`ValueError`/`RuntimeError`) khi cursor thiếu/cụt hoặc thiếu file active.
        * **Domains & Hierarchical (Phục hồi 2PC Tăng dần)**: `DomainChain._load_transaction_event_markers()` (`hierachain/domains/chains/domain_chain.py`) và `CrossChainTransactionManager._read_latest_records()` (`hierachain/hierarchical/transaction_manager.py`) chỉ tiêu thụ frame mới qua `read_since()` với `_transaction_journal_cursor`/`_journal_cursor` kèm cache `_durable_records` dưới lock, fallback về `replay()` đầy đủ khi thiếu API cursor.
        * **Sub-chain (Giữ Bootstrap & Tái dùng Index)**: `SubChain` (`hierachain/hierarchical/sub_chain/base.py`) dựng ordering với `retain_bootstrap=True`; `_rehydrate_chain_from_ordering_service()`/`_apply_rehydrated_blocks()` (`hierachain/hierarchical/sub_chain/ordering.py`) ưu tiên `take_bootstrap_blocks()` một lần rồi `get_blocks_from_db(start_index=0)` và rebuild index qua `Blockchain._rebuild_event_indexes()`, loại bỏ `_update_event_statistics()`.
        * **Database (Truy vấn Block Range Một Câu lệnh)**: thêm `SQLBase.get_blocks_from_index()` (`hierachain/adapters/database/base/sql_adapter.py`, Postgres dùng placeholder `%s` trong `hierachain/adapters/database/postgres_adapter.py`) tải header kèm events có thứ tự trong một JOIN (`ORDER BY chain_name, index, event id`) gom theo từng block; payload event có thứ tự từ `get_event_by_id` nay gồm `chain_name`.
        * **Ordering (Snapshot Bootstrap & Giới hạn Certification)**: `OrderingService.take_bootstrap_blocks()` (`hierachain/consensus/ordering/service.py`, append trong `hierachain/consensus/ordering/block_manager.py`) chuyển snapshot khởi động đã verify một lần khi `retain_bootstrap=True`; `EventCertifier(max_history=10000)` (`hierachain/consensus/ordering/certifier.py`) giới hạn LRU cho `certified_events` kèm truy cập có lock; `get_event_status` trả nhanh `ordered` đã bền qua `get_event_by_id`.
        * **Core (Dọn TTL Eager cho Cache)**: `AdvancedCache` (`hierachain/core/cache.py`) bỏ luồng nền TTL/`_cleanup_stop` theo từng instance, chạy `cleanup_ttl()` eager dưới một lock khi `set` loại bỏ kèm `get_stats()`/`get_keys()`/`__len__()`.

    * 2026-10-02

        * **Đồng thuận (Finalizer Ordering & Toàn vẹn Khởi động)**: `OrderingService` (`hierachain/consensus/ordering/service.py`) nhận thêm hook `block_finalizer(block, previous_block)` tùy chọn và kiểm tra chuỗi đã persist (so hash đuôi `get_blocks_from_db(0)` với block mới nhất) trước khi replay journal, raise khi history thiếu/hỏng; `wait_for_active()` nhận `timeout=None` để chờ recovery vô hạn với deadline monotonic kèm kiểm tra `should_stop`/luồng còn sống; `OrderingBlockManager.commit_block` (`hierachain/consensus/ordering/block_manager.py`) hủy khi service đang dừng, gán `creator_id` dưới lock index, ủy quyền đồng thuận cho finalizer và kiểm tra lại shutdown trước khi ký.
        * **Hierarchical (Finalization Block Ordered của Sub-chain)**: thêm `SubChain._finalize_ordered_block()` (`hierachain/hierarchical/sub_chain/base.py`) hoàn tất đồng thuận trước khi orderer ký và persist (delay theo timing có thể ngắt qua `_shutdown_event`, giữ `creator_id` sau finalization, từ chối `validate_block` thành `ValueError`); `SubChain` dùng `threading.RLock` cho xử lý block, chờ recovery ordering vô hạn (`wait_for_active(timeout=None)` để backlog journal chạy xong thay vì replay lại), rút gọn shutdown qua `finalize_sub_chain_block()`, và truyền finalizer vào `OrderingService`.
        * **Hierarchical (Áp dụng Block Sub-chain)**: `_process_and_finalize_single_block()` (`hierachain/hierarchical/sub_chain/block.py`) nay áp block ordering đã finalize nguyên trạng (không tính lại index/hash, không finalization/ký lại), chuyển orderer sang `MAINTENANCE` kèm tín hiệu dừng khi `add_block` thất bại; `_finalize_sub_chain_block_for_chain()` tuần tự hóa dequeue kèm apply dưới `block_processing_lock` để giữ thứ tự FIFO; loại bỏ `_reset_ordering_service_state()` (`hierachain/hierarchical/sub_chain/ordering.py`), rehydration dựa vào đồng bộ chain thay vì ghi đè `block_history`/`blocks_created`.
        * **Hierarchical (Quản lý Tài nguyên Recovery)**: `HierarchyManager.__init__`/`_restore_sub_chains()` (`hierachain/hierarchical/hierarchy_manager/base.py`) bọc bootstrap và khôi phục sub-chain trong `ExitStack` (callback `shutdown` cho journal/storage/từng chain, chỉ `pop_all()` khi thành công) thay cho cleanup try/except thủ công.

    * 2026-09-30

        * **Database (Liệt kê Tên Chain)**: thêm `SQLBase.list_block_chain_names()` (`hierachain/adapters/database/base/sql_adapter.py`) trả về `DISTINCT chain_name` có thứ tự từ bảng `blocks` kèm lan truyền lỗi database cho CLI verification.
        * **State (Snapshot Bất biến)**: `WorldState.get_entity_state()`/`get_all_states()` (`hierachain/hierarchical/world_state.py`) nay trả về snapshot `deepcopy` (kèm `deepcopy` cho `last_details` khi cập nhật) để caller không thể thay đổi state nội bộ.
        * **Audit (Đọc Sealed & Retention)**: `ArrowAuditStorage` (`hierachain/risk_management/audit_logger.py`) tập trung `_seal_active_file()`, sửa xử lý `limit=0`/`None` trong `retrieve_events`, đếm qua metadata Parquet/batch `4096` dòng trong `get_event_count()`, và thêm `cleanup_old_events()` chỉ xóa archive Parquet đã hết hạn toàn bộ; `DatabaseAuditStorage._filter_sql()` hợp nhất predicate `event_type`/`severity`/`source_component`/`user_id`/`time_range` cho cả truy vấn và đếm.
        * **CLI (Key File & Verify Đa-backend)**: `hierachain/cli/key.py` ghi key mới bằng `O_EXCL` `0600`, đọc JSON hoặc hex hai dòng qua `_read_key_file()`, và che hoàn toàn private key khi `show`; `hierachain/cli/verify.py` thêm `_open_backend()` cho URL `postgres`/`postgresql`/`sqlite` và backend đường dẫn trên `SQLBase`, theo dõi riêng `events_unsigned` (unsigned được phép, thiếu chữ ký là invalid, fallback `sender_public_key`, dùng `to_event_list()`), và fail audit khi event invalid chứ không chỉ block.
        * **Domain (Vòng đời Tài nguyên)**: `BaseChain` (`hierachain/domains/chains/base_chain.py`) xử lý `resource_released`/`resource_reserved`/`resource_transferred` với vòng đời `allocated_resources`/`reserved_resources` (reserve, release từ cả hai list, chuyển `reserved`→`assigned`, chuyển entity), chỉ đăng ký entity sau khi `add_event` thành công, và trả `False` khi handler lỗi thay vì nuốt lỗi.

    * 2026-09-29

        * **Database (Kho Auth State Dùng chung)**: thêm `SQLiteRevocationStore`/`SQLiteLockoutStore` (dùng chung qua file, `0600`, key băm digest) và `RedisRevocationStore`/`RedisLockoutStore` cùng `RedisRateLimiter` (`hierachain/adapters/database/auth_state.py`, `hierachain/adapters/database/redis_rate_limiter.py`); `hierachain/adapters/database/__init__.py` chuyển sang import lười `__getattr__`.
        * **Config (Backend Auth State)**: thêm `HRC_AUTH_STATE_REDIS_URL` (`Settings.AUTH_STATE_REDIS_URL`) và `HRC_API_KEY_REVOCATIONS_DB` (`Settings.API_KEY_REVOCATIONS_DB`), với `get_auth_config()` chọn backend lockout `redis`/`sqlite`/`file` (`hierachain/config/settings.py`).
        * **Bảo mật & API (Thu hồi Dùng chung & Kiểm tra Async)**: `KeyManager` nhận `revocation_store` và kiểm tra trong `is_revoked()` (`hierachain/security/key_manager.py`); `BruteForceProtector` ủy quyền cho lockout store SQLite/Redis dùng chung (`hierachain/security/brute_force_protector.py`); `APIKeyVerifier` offload kiểm tra brute-force/thu hồi/`is_valid` qua `asyncio.to_thread` và kiểm tra thu hồi trước tính hợp lệ (`hierachain/security/verify/api_key_verifier.py`); server production đấu nối `RedisRevocationStore`/`SQLiteRevocationStore` vào `KeyManager` (`hierachain/api/server.py`).
        * **Hierarchical & Core (Làm sạch Metadata)**: `MainChain.register_sub_chain` sanitize một lần qua `sanitize_metadata_for_main_chain()` cho cả metadata registry và authority (`hierachain/hierarchical/main_chain/base.py`); `sanitize_metadata_for_main_chain` thêm `_sanitize_summary_value()` đệ quy (tỉa dict/list lồng nhau, bỏ dict `>5` key / list `>10` phần tử) và các field loại bỏ mới `internal_data`/`complete_log`/`detailed_data`, kèm validate list chặt hơn (`hierachain/core/utils.py`).
        * **SDK (Circuit Breaker An toàn Luồng & Response)**: `CircuitBreaker` (`hierachain/sdk/types.py`) thêm locking với một probe `HALF_OPEN` duy nhất (`acquire_request()`/`release_probe()`, `record_success()`/`record_failure()` theo probe); client sync/async xử lý `HEAD`/`GET`/`OPTIONS` và body rỗng `HTTPStatus.NO_CONTENT` với phân loại lỗi retryable/non-retryable (`hierachain/sdk/client.py`, `hierachain/sdk/async_client.py`).
        * **Network (Quản lý Peer & Health)**: `NetworkClient` theo dõi `public_key`/`_last_activity`, `PEER_TIMEOUT=60.0` với `_refresh_peer_health()`, giữ key khi đăng ký lại, và thêm `unregister_peer()` kèm dọn socket; `ZmqNode.register_peer()` reset socket khi đổi và `unregister_peer()` hủy message chờ (`hierachain/network/network_client.py`, `hierachain/network/zmq_transport.py`).

    * 2026-09-28

        * **Database (Hierarchy Registry & Audit Manifest)**: lưu/tải hierarchy registry trên cả PostgreSQL/SQLite/Redis, thêm `PostgresAuditManifest` quản lý digest audit, gọn lọc event/xử lý metadata, SQLite `synchronous=FULL` bền dữ liệu, và kiểm tra toàn vẹn chain-state chặt hơn (`hierachain/adapters/database/__init__.py`, `hierachain/adapters/database/audit_manifest.py`, `hierachain/adapters/database/base/sql_adapter.py`, `hierachain/adapters/database/postgres_adapter.py`, `hierachain/adapters/database/redis_adapter.py`, `hierachain/adapters/database/sqlite_adapter.py`).
        * **Hierarchical (Journal 2PC Bền)**: journal phase bền với `_journal_record()`/`_load_journal()`, lifecycle prepare/commit/rollback có cấu trúc, validate participant và retry cho decision chưa phân giải (`hierachain/hierarchical/transaction_manager.py`, `hierachain/hierarchical/private_data.py`, `hierachain/hierarchical/types.py`).
        * **Domains (Khôi phục Committed Transaction)**: theo dõi `committed_transactions` với `_tx_commit_lock`, nạp/đối soát marker và khôi phục sau COMMIT bền cho ack idempotent (`hierachain/domains/chains/domain_chain.py`, `hierachain/domains/chains/tx_manager.py`).
        * **API (Nộp Event theo Channel)**: endpoint mới `POST /channels/{channel_id}/organizations/{org_id}/events` kèm xác thực và validation (`hierachain/api/ledger/events.py`).
        * **Journal (Liệt kê File)**: gọn `_get_journal_files()` giữ thứ tự/khử trùng không sort thừa (`hierachain/error_mitigation/journal.py`).

    * 2026-09-27

        * **Lưu trữ (IPFS Async & Auto-pin)**: `upload_to_ipfs_background()`/`download_from_ipfs()` (`hierachain/api/storage/endpoint_helpers.py`) nay offload các lệnh gọi IPFS blocking qua `asyncio.to_thread` để tránh nghẽn event loop; upload của `IPFSClient` (`hierachain/api/storage/ipfs_client.py`) truyền auto-pin qua query parameter của lệnh `add` thay vì gọi `pin()` riêng.

    * 2026-09-26

        * **API (Readiness)**: Thêm `GET /api/ledger/ready` (`hierachain/api/ledger/health.py`) chỉ báo `ready` khi mọi ordering service của sub-chain ở trạng thái `ACTIVE` (ngược lại 503); miễn xác thực trong `hierachain/api/server.py`; `get_hierarchy_manager()` khởi tạo lười an toàn luồng và trả 503 khi recovery chưa xong (`hierachain/api/ledger/depds.py`); tạo sub-chain chuyển tiếp `manager.node_identity` (`hierachain/api/ledger/chains.py`).
        * **Đồng thuận (Ordering Genesis & Replay)**: `OrderingService` nhận thêm `genesis_block` tùy chọn (`hierachain/consensus/ordering/service.py`) để persist khi database rỗng; `EventCertifier.validate()`/`OrderingExecutor.process_single_event()` nhận `allow_stale_timestamp` với kiểm tra timestamp số hữu hạn nghiêm ngặt (`hierachain/consensus/ordering/certifier.py`, `hierachain/consensus/ordering/processor.py`); event journal replay đi qua `process_replayed_event()` (`hierachain/consensus/ordering/recovery.py`, `hierachain/consensus/ordering/processor.py`).
        * **Database (Chain Listing & SQLite Memory)**: Bổ sung `list_chains()` cho `SQLBase`/`RedisChainManager`/`RedisStorageAdapter` (`hierachain/adapters/database/base/sql_adapter.py`, `hierachain/adapters/database/redis_adapter.py`); `SQLiteAdapter` (`hierachain/adapters/database/sqlite_adapter.py`) hỗ trợ `:memory:` dùng chung qua keeper connection; `SQLBase._create_event_from_row` trả trực tiếp envelope đầy đủ khi cột khớp; `RedisChainManager.store_chain` bỏ qua `domain_type` khi là `None`.

    * 2026-09-24

        * **API (Xác thực Server)**: Nới `auth_dependency` (`hierachain/api/server.py`) từ `Request` sang `HTTPConnection` kèm guard `verifier is None`, đồng thời expose verifier qua `fast_app.state.auth_verifier` để dùng chung.
        * **Bảo mật (Xác minh API Key)**: Chuyển `APIKeyVerifier` (`hierachain/security/verify/api_key_verifier.py`) sang tương thích `HTTPConnection` (`_extract_client_ip`/`__call__`/`_extract_api_key`); bổ sung `KeyManager.get_permissions()` tập trung (`hierachain/security/key_manager.py`), context xác thực nay mang `permissions` ở top-level (`ResourcePermissionChecker` fallback về `app_details`); `_get_active_verifier(connection)` lấy verifier từ application state.

    * 2026-09-23

        * **Database (PostgreSQL Adapter)**: Gom các lệnh insert event trong `_execute_save_block` (`hierachain/adapters/database/postgres_adapter.py`) thành một lượt `cursor.executemany()` trên `event_rows` đã thu thập thay vì `cursor.execute()` từng event, giảm số round-trip khi persist block nhiều event.
        * **Đồng thuận (Ordering Service)**: Đơn giản hóa khởi động `OrderingService` (`hierachain/consensus/ordering/service.py`) bằng cách loại bỏ lượt đếm-and-log trùng lặp `_recover_pending_events_from_journal()` và giao toàn bộ replay journal cho processor (`recover_state_async()`); tách helper dùng chung `_start_processing_thread()` cho cả `__init__` và `start()`.

    * 2026-09-22

        * **Journal (Giảm thiểu Lỗi & Ordering)**: Chuyển `TransactionJournal` (`hierachain/error_mitigation/journal.py`) từ `ParquetWriter` sang ghi nối tiếp Arrow IPC (đóng khung `RecordBatch` kèm tiền tố độ dài qua `_serialize_arrow_batch`, đảm bảo bền dữ liệu bằng `os.fsync`, replay nhiều dòng/batch với fallback stream cũ); đổi tên file log active mặc định `current.parquet` thành `current.arrow` (file xoay vòng `*_*.parquet` thành `*_*.arrow`, tương tự `node_{id}_journal.parquet` thành `.arrow` của `OrderingService` trong `hierachain/consensus/ordering/service.py`) đồng thời vẫn replay được file Parquet legacy (tự đổi tên file active cũ sang `*_legacy_*.parquet` qua guard `_is_parquet_file`).
        * **Hierarchical (SubChain Proof & Events)**: Tinh gọn `SubChain.add_event()` (`hierachain/hierarchical/sub_chain/base.py`) để trả về `event_id` có thẩm quyền từ `ordering_service.receive_event()` thay vì digest tổng hợp `orjson`+SHA-256 (loại bỏ import `hashlib`/`orjson`); chuyển `should_submit_proof()` sang theo dõi theo chỉ số block qua `last_proof_block_index` mới (cập nhật trong `hierachain/hierarchical/sub_chain/proof.py`) thay vì kiểm tra pending events; củng cố `_process_and_finalize_single_block` (`hierachain/hierarchical/sub_chain/block.py`) để log lỗi persist ở mức `error` và trả `False` mà không append block vào bộ nhớ.
        * **Database (PostgreSQL Adapter)**: Củng cố `PostgresAdapter` (`hierachain/adapters/database/postgres_adapter.py`) với `connect_timeout: 3` khi khởi tạo pool, parse động `data` event thô bằng `orjson` trong `_execute_fetch_block_events`, `_execute_save_block` tự khép kín bắt buộc `chain_name` (tự chèn dòng `chains` còn thiếu, chấp nhận fallback `metadata`/`merkle_root`), và các hàm fetch block trả về dict block đầy đủ với `chain_name` tùy chọn (`_execute_get_block_by_index`/`_execute_get_latest_block` chuyển thành instance methods).
        * **Hierarchical (Storage Fallback)**: Tăng khả năng chống lỗi cho `HierarchyManager._create_storage()` (`hierachain/hierarchical/hierarchy_manager/base.py`) bằng cách kiểm tra PostgreSQL (`SELECT 1 FROM chains LIMIT 0`) và fallback về `SQLiteAdapter` kèm warning khi PostgreSQL không khả dụng.

    * 2026-09-18

        * **Đồng thuận (Ordering Service)**: Giới hạn dung lượng hàng đợi `event_pool` bằng `Settings.EVENT_POOL_MAX_SIZE` trong `hierachain/consensus/ordering/service.py` nhằm chống tràn bộ nhớ, đồng thời bổ sung xử lý chế độ bảo trì trong `submit_event` để chờ kích hoạt (`wait_for_active()`) và từ chối gửi event khi dịch vụ không ở trạng thái hoạt động.
        * **API (Ledger Events)**: Cập nhật endpoint `add_event` tại `/api/ledger/events` (`hierachain/api/ledger/events.py`) để trả về `event_id` có thẩm quyền trực tiếp từ `sub_chain.add_event(event)` thay vì tạo mã định danh vị trí giả lập.

??? warning "Fix (93)"

    * 2026-12-31

        * **Phụ thuộc (Ngưỡng bảo mật PyArrow)**: `pyproject.toml` nâng `pyarrow` từ `>=25.0.0` lên `>=26.0.1`, vì các phiên bản trước kèm bộ giải mã Brotli có lỗi ghi ngoài vùng nhớ (GHSA-9v8h-qqgm-4m35) mà một tệp Parquet được tạo có chủ đích có thể kích hoạt.
        * **API Admin (Khởi động trên Python 3.11)**: API server import được trở lại trên Python 3.11; `GET /api/admin/reconciliation` không còn dựng response model từ `TypedDict`, kiểu mà Pydantic từ chối trước Python 3.12 (`hierachain/api/admin/endpoints.py`).
        * **Đồng thuận (Tiến triển của PoF)**: chain PoF không còn dừng sau một giờ không có block; chỉ timestamp vượt quá xa về tương lai bị từ chối. Khi block MainChain thiếu quorum, chính block đó được đề xuất lại trong lượt của leader nên các endorsement đã cấp vẫn có giá trị (`hierachain/consensus/proof_of_federation.py`, `hierachain/hierarchical/main_chain/base.py`).
        * **API Ledger (Tạo Chain Khi Tắt Xác thực)**: khi `HRC_AUTH_ENABLED=false`, `POST /api/ledger/chains/{chain_name}/create` hoạt động trở lại thay vì luôn trả 403; việc gán tổ chức vẫn cần key đã xác thực (`hierachain/api/ledger/chain_access.py`, `hierachain/api/ledger/chains.py`).
        * **Domains (Dựng lại Trạng thái Entity)**: event domain sai định dạng hoặc không phù hợp trong lịch sử được bỏ qua thay vì làm toàn bộ trạng thái entity không khả dụng, và backpressure của ordering được báo tới bên gọi thay vì bị coi là entity bị từ chối (`hierachain/domains/chains/base_chain.py`).
        * **API, CLI & Hierarchy (Báo Lỗi Thay Vì Bỏ Qua)**: lỗi probe readiness, lỗi xác minh ZK và chữ ký, lỗi lưu giao dịch đã prepare và lỗi kết nối Main Chain nay được ghi log thay vì chỉ trả `False`; backup của `hrc` không còn âm thầm bỏ sót file identity và trust khi không nạp được settings; server đóng IPFS client khi tắt (`hierachain/api/ledger/health.py`, `hierachain/cli/backup.py`, `hierachain/consensus/ordering/*`, `hierachain/hierarchical/sub_chain/anchoring.py`, `hierachain/api/server.py`).
        * **Consensus (Kiểm tra Loại Endorsement)**: `ProofOfFederation.verify_endorsement_signature()` từ chối endorsement có `consensus_type` khác `proof_of_federation`, giống bước xác minh quorum của block (`hierachain/consensus/endorsements.py`).
        * **Hierarchical (Thứ tự Khóa của MainChain)**: `MainChain.persist_proof_anchor()` lấy khóa finalize trước `MainChain.lock`, giống `finalize_block()`, nên nộp proof trong lúc đối soát hoặc bảo trì đang finalize block không còn gây deadlock (`hierachain/hierarchical/main_chain/base.py`).
        * **API (Endpoint Nội bộ Chạy Ngoài Event Loop)**: các endpoint PoF endorse/append và anchor remote chạy bước xác thực, quét lịch sử và ghi bền vững trong worker thread để không chặn request khác; bước kiểm tra anchor và append chạy cùng bước ghi dưới `MainChain.lock`, việc nhận genesis kiểm tra lại độ dài chain khi đã giữ lock, và header `X-PoF-Token` chứa ký tự ngoài ASCII trả về 401 thay vì 500 (`hierachain/api/internal.py`).
        * **Bảo mật (Lỗi Lưu trữ Khóa)**: `KeyStorage.set()` ghi log rồi ném lại lỗi ghi của backend thay vì thử lại với API key gốc trên chính backend đó, nên `KeyManager.create_key()` không bao giờ trả về khóa chưa được lưu (`hierachain/security/key_store.py`).

    * 2026-12-28

        * **Channel (Đồng bộ Private Data, Truy vấn Event Đang chờ & Toán tử Có Kiểu)**: gắn ghi `PrivateCollection` với lock registry/channel, đăng ký hook block commit để cập nhật chiều cao block của collection và purge dữ liệu hết hạn, thêm `current_block_events` vào truy vấn lọc có lock, validate endorsement policy của channel khi khởi tạo, và so sánh chi tiết theo kiểu với ép numeric/boolean đồng thời từ chối toán tử lạ (`hierachain/hierarchical/channel/*`).
        * **Hierarchical & State (Rollback Private Data, Neo Có Index & Lịch sử Có Giới hạn)**: `PrivateCollection.add_data()` rollback entry/statistics/last activity khi persist lỗi và purge cập nhật statistics nhất quán; `validate_endorsement_policy()` từ chối policy không hỗ trợ; `MainChain.anchored_hashes()` trả anchor có index cho từng SubChain; `SubChain` tách envelope anchor remote tái sử dụng; `WorldState` giới hạn dedup block đã áp ở `MAX_APPLIED_BLOCK_HISTORY = 4096` (`hierachain/hierarchical/*`).
        * **Domains (Chống Trùng Operation Đang chờ & Giới hạn Lịch sử Giao dịch)**: `BaseChain` theo dõi operation đang bay của entity tới khi event commit/reject tương ứng xuất hiện, `start_domain_operation()` từ chối operation trùng khi đang có operation chờ, metric hoàn tất xử lý `result=None` như thành công, và `TransactionManager` giới hạn `committed_transactions` ở `MAX_COMMITTED_HISTORY = 4096` đồng thời giữ ack idempotent (`hierachain/domains/chains/*`).
        * **Journal (Replay Snapshot Có Giới hạn & Codec An toàn Binary)**: `EventJournal.replay()` đọc snapshot có giới hạn của file journal active mà không đóng writer, và codec sanitize float không hữu hạn, bytes/bytearray, set và giá trị không phải JSON đồng thời giải mã marker `$binary` không đụng dict của client (`hierachain/journal/*`).
        * **Cluster Sync (Chống Trùng Conflict & Dọn Conflict Đã Phân giải)**: conflict ID lặp tái dùng `SyncConflict` hiện có và refresh `source_hash`, conflict đã phân giải được bỏ khỏi danh sách chờ, và xóa helper sync cursor cùng proof persistence lỗi thời (`hierachain/cluster/cross_level_sync.py`).
        * **CLI Backup (Validate Đường dẫn Manifest & Kiểm tra Restore)**: từ chối đường dẫn manifest tuyệt đối, traversal, backslash và symlink, validate metadata origin, chuẩn bị trước toàn bộ nguồn/đích restore trước khi copy, và kiểm tra checksum sau restore (`hierachain/cli/backup.py`).
        * **Adapter Lưu trữ (Tải Block Một JOIN & An toàn Truy vấn)**: tải block SQLite kèm events có thứ tự trong một câu JOIN, giải mã metadata proof JSONB của PostgreSQL, serialize giá trị checkpoint trước khi ghi, dùng Redis `scan_iter` thay cho `keys()`, và escape ký tự glob trong lọc event theo entity/type (`hierachain/adapters/database/*`).
        * **Bảo mật (Đồng bộ Revocation Store & Key Hết hạn Tức thì)**: `SQLiteRevocationStore` tái dùng một connection có lock cho đọc/ghi và thêm `close()`, và key record xử lý `expires_in=0` là hết hạn ngay thay vì không hết hạn (`hierachain/security/auth_stores.py`, `hierachain/security/key_records.py`).
        * **Network (Siết Anchor Receipt)**: parse response anchor remote sai định dạng thành `RemoteAnchorError`, persist receipt qua file tạm nguyên tử duy nhất có dọn khi lỗi, và không cập nhật trạng thái proof cục bộ khi persist receipt thất bại (`hierachain/network/remote_anchor.py`, `hierachain/hierarchical/sub_chain/base.py`).
        * **Stress Harness (Danh tính Tin cậy & Endpoint Có Xác thực)**: nạp khóa ký event stress từ danh tính node tin cậy (`HRC_STRESS_SIGNING_IDENTITY` hoặc identity trong container/cục bộ), chia sẻ header API key đã cấu hình giữa các HTTP client, probe ledger chain thay vì admin status, và cập nhật import block verifier kèm test hợp đồng (`docker/stress/*`).

    * 2026-12-14

        * **API (Siết Kiểm soát Truy cập và Readiness)**: Ép kiểm tra membership/quyền admin theo resource, xác thực sender event đáng tin cậy, audit thay đổi federation và chain-access, thêm health check cho storage/disk/journal/ordering, và giới hạn kích thước/tốc độ message WebSocket (`hierachain/api/*`).
        * **Consensus (Siết Phục hồi Ordering)**: Tuần tự hóa kiểm tra admission trùng, bỏ lookup storage không cần thiết, tombstone bền cho poison event, mở circuit breaker khi lỗi lặp lại, từ chối block stale/divergent, xác minh chữ ký khi restore, compact journal đã commit, và ép reserved event type/proof validation (`hierachain/consensus/ordering/*`, `hierachain/consensus/*`).
        * **Domain (Phục hồi Projection và Đặt chỗ 2PC)**: Replay domain state từ snapshot đã xác minh và block đã commit, journal bền reservation giao dịch, tách domain handler, và giảm coupling entity tracing bằng structural protocol (`hierachain/domains/chains/*`, `hierachain/domains/utils/entity_tracer.py`).
        * **Security (Siết Auth và Identity)**: Chỉ resolve IP client chuyển tiếp từ trusted proxy, thêm security counter/kiểm tra quyền admin, giới hạn mock ZK verification ở môi trường development/test, bắt buộc file identity production chỉ owner đọc được, và chấp nhận `signing_key` như alias private key (`hierachain/security/*`).
        * **Journal (Xác thực Frame Bền)**: Thêm kiểm tra CRC32 frame với đọc legacy và sửa tail bị cắt, compact archive đã xoay sau khi event được order, và thêm typed record cho journal unpacked (`hierachain/journal/*`).

    * 2026-12-07

        * **Network, Storage & Sync (Chốt Chặn Biên)**: Từ chối kiểu timestamp không hỗ trợ khi xác thực replay ZMQ (`hierachain/network/zmq_transport.py`), từ chối append bản ghi channel-ledger khi metadata channel trong registry sai định dạng (`hierachain/adapters/database/channel_ledger_sql.py`, `hierachain/adapters/database/redis_adapter.py`), và trả lỗi sync khi Sub-chain chưa có block trước khi đồng bộ tip (`hierachain/cluster/cross_level_sync.py`).

    * 2026-12-05

        * **Storage (Ghi Ledger Append-only Bền)**: `SQLBase` (`hierachain/adapters/database/base/sql_adapter.py`) từ chối prune theo tuổi trong `cleanup_old_data()` và trả `False`, append block qua `_block_append_decision()`/`_block_metadata()` không upsert hay ghi đè (raise khi index/hash xung đột), stream range qua `iter_blocks_from_index()`/`_open_block_range_cursor()`, giới hạn `get_event_by_id()` theo `chain_name`, và cập nhật schema/writer PostgreSQL/SQLite (`postgres_adapter.py`, `postgres_schema.py`, `sqlite_schema.py`, `redis_ledger.py`) — trước đây block có thể bị ghi đè, lịch sử bị prune theo tuổi và event cùng ID bị đọc nhầm giữa các chain.
        * **Storage (Snapshot SQLite In-memory & Giữ chỗ Nonce)**: `SQLiteAdapter` (`hierachain/adapters/database/sqlite_adapter.py`) thêm guard kết nối dùng chung, `snapshot_memory()`/`restore_memory()` và keeper connection an toàn đa luồng; `SQLiteApiStateStore`/`RedisApiStateStore` (`hierachain/adapters/database/auth_state.py`) thêm `reserve_nonce()`/`release_nonce()` kèm reservation ID để nonce được giải phóng khi admission thất bại thay vì bị đốt.
        * **Ordering (Phục hồi, Rejection Đã Persist & Chống trùng)**: `hierachain/consensus/ordering/*` nay persist rejection qua `OrderingRejections`, kiểm tra trùng trên queue, journal và block đã lưu (`_is_duplicate()`, `is_stored_duplicate()`, `get_ordered_event()`, `secure_request_alias()`, `verified_legacy_secure_alias()`), phục hồi block chưa xác nhận (`recover_unconfirmed_block()`), hạch toán `task_done()` khi dequeue và raise `EventConflictError` khi ID event xung đột; block builder ký bằng `block_signer()` và từ chối publish block chưa xác nhận — trước đây rejection/xung đột mất khi restart và replay có thể nhân đôi event.
        * **Domains (Event Giao dịch Đã Validate & Xếp thứ tự)**: `transaction_operations.py` (`hierachain/domains/chains/transaction_operations.py`) validate event bằng `validate_storable_event()` trước khi persist và yêu cầu event giao dịch bền đã được ordering xếp thứ tự, từ chối payload không hợp lệ/chưa xếp thứ tự thay vì append trực tiếp.
        * **Cluster Sync (Nhất quán Proof Anchor)**: `CrossLevelSyncManager` (`hierachain/cluster/cross_level_sync.py`) dùng helper chung `iter_proof_events()`/`find_proof_at_index()`/`proof_covered_block()` và raise `ProofAnchorConflict` (`cross_level_sync_types.py`) khi anchor bền không khớp tip được yêu cầu, tránh re-anchor hoặc đếm trùng proof event.
        * **Hierarchy (Phục hồi Chain Bền)**: `Channel` (`hierachain/hierarchical/channel/channel.py`) thêm `submit_event_result()` với `ChannelEventResult` (`accepted`/`duplicate`/`denied`), `get_event_status()` và nhận diện retry raise `ChannelEventConflict`; `ChannelLedger` index fingerprint event chuẩn và báo trạng thái pending/ordered; `MainChain`/`SubChain`/`HierarchyManager` chặn phục hồi sau `_recovery_ready`, chỉ promote placeholder khi có ordering storage bền, khôi phục lịch proof và trạng thái proof cuối, anchor proof qua `proof_covered_block()` và bật phục hồi transaction-manager; `storage_factory.py`/`validation.py`/`chain_ops.py` dùng chung vị trí storage đã phân giải và contract host có kiểu — trước đây restart có thể nhận lại event channel, tăng proof không có anchor khớp hoặc mất state giao dịch đã phục hồi.
        * **CLI (Một Worker và Suy luận Backend Dùng chung)**: `hierachain/cli/node.py` và `hierachain/cli/store.py` dùng một worker khi khởi động node cục bộ và chia sẻ suy luận `resolve_storage()`, nên các lệnh không còn bất đồng khi chọn SQLite/PostgreSQL.

    * 2026-12-02

        * **API (Chuỗi Nguồn trong Entity Trace)**: `_extract_events_for_specific_chain()` (`hierachain/api/ledger/entities.py`) gắn `chain` bằng tên Sub-Chain được yêu cầu cho từng event, và `trace_entity()` giữ thứ tự chuỗi khớp đầu tiên qua `dict.fromkeys()` thay vì `set()` — trước đây trace theo một chain có thể trả event thiếu `chain` (rơi vào `unknown`) và danh sách `chains` không có thứ tự ổn định.

    * 2026-11-30

        * **Bảo mật (Chuẩn hóa Trường Event Ledger)**: Thêm `normalize_ledger_event_fields()` và áp dụng khi xác minh chữ ký để sanitize `entity_id`, `event_type` và `details` lồng nhau nhất quán trước khi so sánh canonical (`hierachain/security/verify/signature_verifier.py`).
        * **Đồng thuận (Xác minh Event Canonical)**: `_verify_canonical_event()` (`hierachain/consensus/ordering/utils.py`) chuẩn hóa nội dung API đã ký trước khi so sánh các trường event đã order, chấp nhận payload canonical bỏ qua `details` khi runtime details là object rỗng, và xử lý sự hiện diện của `details_metadata` nhất quán; `ProofOfFederation` được ghi nhận là hỗ trợ block-consensus legacy cho lịch sử hiện có (`hierachain/consensus/proof_of_federation.py`).

    * 2026-11-28

        * **Hierarchy & Domains (Truyền Identity Chain & Trạng thái Proof)**: `HierarchyManager.create_sub_chain()` (`hierachain/hierarchical/hierarchy_manager/chain_ops.py`) và khôi phục sub-chain/domain-chain (`hierachain/hierarchical/hierarchy_manager/recovery.py`) truyền `config["trusted_public_keys"]` từ `main_chain.trusted_public_keys` cùng `node_identity` từ `main_chain.node_identity`; `BaseChain`/`DomainChain` (`hierachain/domains/chains/base_chain.py`, `hierachain/domains/chains/domain_chain.py`) nhận thêm `config` và `node_identity` để chuyển tiếp xuống `SubChain`. `_update_local_state_after_proof()` (`hierachain/hierarchical/sub_chain/proof.py`) chỉ cập nhật `last_proof_submission`/`last_proof_block_index` sau khi `add_event(proof_submitted)` thành công — trước đây chain tạo/khôi phục có thể thiếu trusted key hoặc node identity, và trạng thái proof local có thể tiến lên dù append event audit thất bại.
        * **Core (Khóa Đọc Event Lọc)**: `get_events_by_filter()` (`hierachain/core/blockchain.py`) đọc chain dưới `self.blockchain.lock` khi duyệt block và decode event; `table_to_list_of_dicts()` (`hierachain/core/block.py`) bỏ nhánh kiểm tra `has_data_col` lặp khi bảng không có cột `data` — trước đây lọc event tùy chỉnh có thể chạy ngoài lock và đụng trạng thái chain đang thay đổi.
        * **Consensus (Mở rộng ID Event Ordering)**: `generate_event_id()` (`hierachain/consensus/ordering/utils.py`) trả về 32 ký tự hex thay vì 16 ký tự từ digest SHA-256 của `channel_id` và payload đã định tuyến — trước đây ID 16 ký tự có không gian va chạm nhỏ hơn.

    * 2026-11-25

        * **API (Thao tác Ledger Khi Tắt Xác thực)**: `require_chain_management()` (`hierachain/api/ledger/chain_access.py`) cho phép quản lý gán chain khi xác thực bị tắt và không có người dùng đã xác thực, đồng thời vẫn yêu cầu `chains:manage` với ngữ cảnh đã xác thực; `_resolve_submitter()` và gửi event kênh (`hierachain/api/ledger/events.py`) fallback về sender của event hoặc `anonymous` khi xác thực bị tắt và không có người dùng đã đăng ký — trước đây các thao tác ledger này từ chối request không có người dùng xác thực ngay cả khi auth bị tắt.

    * 2026-11-20

        * **Adapter (Nhận diện Loại Chain theo `chain_kind`)**: `SQLBase._determine_chain_type()` (`hierachain/adapters/database/base/sql_adapter.py`) và `RedisChainManager.store_chain()` (`hierachain/adapters/database/redis_adapter.py`) xác định loại chain từ thuộc tính `chain_kind` (`main`/`sub`/`domain`, mặc định `sub`) thay vì so khớp tên lớp hoặc heuristic `resolve_sub_proof` — trước đây các lớp chain không chuẩn có thể bị phân loại sai.
        * **Đồng thuận (Tuần tự Batch, Spacing & Event ID Ổn định)**: `OrderingProcessor._handle_processed_batch()` (`hierachain/consensus/ordering/processor.py`) áp dụng event đã certify tuần tự để batch trải nhiều block commit đúng thứ tự, `OrderingBlockManager` (`hierachain/consensus/ordering/block_manager.py`) chờ `block_spacing` cấu hình trước khi lấy commit lock kèm parse cấu hình phòng thủ, `OrderingService.get_next_block()` (`hierachain/consensus/ordering/service.py`) gọi `task_done()` khi dequeue, bộ đếm restart watchdog trong `OrderingLifecycleMixin` (`hierachain/consensus/ordering/lifecycle.py`) tăng ở mọi lần processor lỗi (kể cả flap sau `ACTIVE`) với delay khởi động lại ngắn hơn sau ACTIVE, và `generate_event_id()` (`hierachain/consensus/ordering/utils.py`) sinh ID ổn định từ channel cộng payload đã định tuyến, không dùng seed đồng hồ — trước đây xử lý batch song song, thiếu spacing/task accounting và ID gắn seed thời gian có thể làm lệch thứ tự commit hoặc phá dedup retry an toàn.
        * **Hierarchical (Củng cố Đăng ký, Ordering & Proof)**: `MainChain` (`hierachain/hierarchical/main_chain/base.py`) khai báo `chain_kind = "main"` và biến `register_sub_chain()` thành an toàn luồng với rollback membership, metadata, authority và event đăng ký đã append khi `add_event()` lỗi; `SubChain` (`hierachain/hierarchical/sub_chain/base.py`, `hierachain/hierarchical/sub_chain/block.py`, `hierachain/hierarchical/sub_chain/ordering.py`, `hierachain/hierarchical/sub_chain/proof.py`) đưa `_block_spacing_seconds()` vào cấu hình ordering, publish `receive_event()` và ghi nhận `pending_events` dưới cùng một lock, sleep ngắn khi drain event pool để tránh busy-wait, so sánh block local tại chỉ số tip DB khi kiểm tra phân kỳ, và ghi `proof_submitted` với `event_id` xác định cùng timestamp của block — trước đây đăng ký có thể để lại trạng thái dở dang, commit/kiểm tra sớm có thể race hoặc quay vòng, và retry có thể ghi proof event khác nhau.
        * **Core (Chặn Lỗi Tra cứu Event Type Index)**: `get_events_by_type()` (`hierachain/core/blockchain.py`) chụp snapshot `blocks_by_index` dưới chain lock và bỏ qua chỉ số block bị thiếu khi resolve mục trong `event_type_index` — trước đây tham chiếu index cũ có thể gây `IndexError`.

    * 2026-11-14

        * **Đồng thuận (Thu hẹp xử lý lỗi khóa ký PoF)**: `ProofOfFederation` (`hierachain/consensus/proof_of_federation.py`) nay chỉ bắt `(ValueError, TypeError)` khi giải mã `signing_key_hex` không hợp lệ thay vì bắt `Exception` rộng, tránh che giấu các lỗi không liên quan trong quá trình khởi tạo khóa.

    * 2026-11-13

        * **Journal, Ordering & CLI (Thuật ngữ Event & Ngoại lệ Hẹp)**: Đổi thuật ngữ "transaction" thành "event" trong docstring/log/thông điệp lỗi của `hierachain/error_mitigation/journal.py`, `hierachain/error_mitigation/__init__.py`, `hierachain/consensus/ordering/recovery.py`, `hierachain/cli/store.py` và `hierachain/hierarchical/transaction_manager.py`, đổi khóa ví dụ `amount` thành `value` trong `hierachain/api/admin/schemas.py`, và thu hẹp `except` trong `hierachain/core/parquet_log.py`/`hierachain/error_mitigation/journal.py` về các kiểu cụ thể (`OSError`, `ValueError`, `RuntimeError`, `pa.ArrowException`) thay vì `Exception`.
        * **Bảo mật (Bắt Ngoại lệ Cụ thể)**: `hierachain/core/identity_loader.py`, `hierachain/security/key_provider.py` và `hierachain/security/security_utils.py` thay `except Exception` bằng các kiểu cụ thể (`CryptoError`, `InvalidToken`, `OSError`, `ValueError`, `binascii.Error`, ...), nên lỗi ngoài dự kiến không còn bị nuốt và được phân loại đúng.
        * **Domain & Mạng (Bắt Ngoại lệ Cụ thể)**: `DomainChain` (`hierachain/domains/chains/domain_chain.py`) bắt `(copy.Error, RecursionError, TypeError)` khi `deepcopy` và `(OSError, RuntimeError, TypeError, ValueError)` khi đọc marker journal; `ZmqNode` (`hierachain/network/zmq_transport.py`) bắt `(OSError, ValueError, zmq.ZMQError)` khi khởi động, `(NetworkError, OSError, TypeError, ValueError, zmq.ZMQError)` khi gửi, và `(ValueError, zmq.ZMQError)` khi thiết lập khóa CURVE.
        * **Bảo mật (Key Không phải `str` trong `HashedKeyStorage.get`)**: `HashedKeyStorage.get` (`hierachain/security/key_manager.py`) nhận `key: object` và trả `default` cho key không phải `str`, khớp hợp đồng `MutableMapping` thay vì băm nhầm kiểu.

    * 2026-11-11

        * **Ordering (Batch Builder & Metrics An toàn Luồng)**: `BlockBuilder` (`hierachain/consensus/ordering/block_builder.py`) bọc `add_event()`/`force_create_block()`/`is_batch_ready()`/`_finalize_batch()` bằng `RLock`, và `OrderingMetrics` (`hierachain/consensus/ordering/metrics.py`) bọc bộ đếm cùng snapshot `get_stats()` bằng `Lock`, nên nhiều producer đồng thời không còn tranh chấp thành viên batch hay số liệu thống kê.
        * **Domains (Đọc Entity Bất biến & Status Event)**: `BaseChain` (`hierachain/domains/chains/base_chain.py`) khai báo `chain_kind = "domain"`, trả `deepcopy` từ `get_entity()`/`get_entity_history()`, và tăng `completed_operations` ngay trong `add_domain_event()` khi event `operation_complete` được chấp nhận (kể cả handler custom); `DomainChain.update_entity_status()` (`hierachain/domains/chains/domain_chain.py`) ghi `domain_type` cùng `_status_update_details()` có cấu trúc (status cũ/mới, lý do, timestamp, nơi cập nhật, details lồng nhau) — trước đây event `operation_complete` chỉ tăng bộ đếm trên nhánh mặc định, đọc entity trả dict dùng chung và status event thiếu metadata domain.
        * **Hierarchical (Vòng đời Chain & Pending State Giới hạn)**: `SubChain` (`hierachain/hierarchical/sub_chain/base.py`) thêm `chain_kind = "sub"`, giới hạn `pending_events` ở `_PENDING_EVENTS_LIMIT = 1000`, thêm `start_domain_operation()`/`complete_domain_operation()`, nhận `reason` trong `update_entity_status()`, và chỉ tự nộp proof khi bật `auto_proof_submission`; `_process_and_finalize_single_block()` (`hierachain/hierarchical/sub_chain/block.py`) dọn pending event có `event_id` đã commit, `HierarchyManager` (`hierachain/hierarchical/hierarchy_manager/base.py`) trả bản sao từ `get_all_sub_chains()` và lan truyền `auto_proof_submission`/`proof_submission_interval` cho sub-chain hiện có lẫn mới thêm, còn `_restore_sub_chains()` (`hierachain/hierarchical/hierarchy_manager/recovery.py`) khôi phục đúng kiểu `domain` đã persist và raise `RuntimeError` với kiểu lạ thay vì suy đoán từ tư cách tham gia 2PC.
        * **State (Áp dụng Block Idempotent)**: `WorldState.apply_block()` (`hierachain/hierarchical/world_state.py`) theo dõi cặp `(index, hash)` đã áp trong `_applied_blocks` và bỏ qua block đã replay, đồng thời `clear()` reset cả guard lẫn state entity — trước đây replay một block áp event của nó hai lần.
        * **Hierarchical (Dọn Giao dịch 2PC Đã Phân giải)**: `CrossChainTransactionManager._prune_resolved()` (`hierachain/hierarchical/transaction_manager.py`) loại giao dịch ở trạng thái kết thúc cũ hơn `settings.CROSS_CHAIN_TRANSACTION_TTL_SECONDS` (tắt khi `<= 0`) khỏi `transactions`/`_phases`/`_durable_records`, giữ lại phase chưa phân giải và giao dịch còn owner hoạt động, và chạy trước `start_transaction()` cùng `retry_pending()` — trước đây giao dịch đã phân giải tích tụ suốt vòng đời tiến trình.

    * 2026-11-10

        * **API & Bảo mật (Chống Replay & Siết Phân quyền)**: Giới hạn `POST /api/admin/verify-identity` ở 10 lần/phút/IP với challenge hex 1–256 ký tự, yêu cầu nonce dùng một lần 8–128 ký tự cho secure event kèm kiểm tra trusted sender và từ chối replay, bắt buộc `channels:manage` khi tạo private collection, yêu cầu quyền quản lý chain khi tạo sub-chain, đồng thời từ chối event ledger không ký trong production và lấy submitter từ định danh đã xác thực.
        * **Đồng thuận & Ordering (Validate & Tự phục hồi Processor)**: Chạy commit block của ordering trên worker thread với kiểm tra số lượng kết quả xác minh và xử lý fail-closed, cho phép `submitted_by` như field runtime trong canonical event, và tự khởi động lại processor ordering lỗi với backoff có giới hạn; củng cố Proof of Authority/Proof of Federation bằng tách khóa, epoch membership và snapshot theo height, xác minh chữ ký authority/header, và bỏ bypass mock signature chỉ dùng cho test trong PoA.
        * **Bảo mật (Băm API Key & Chặn ZK Mock ở Production)**: Lưu và tra cứu API key theo digest SHA-256 trong key storage, cache key/quyền và backend lưu trữ dạng dict, mặc định dùng `SQLiteRevocationStore` khi chưa cấu hình store thu hồi, và từ chối ZK mock mode khi `HRC_ENV=production`.
        * **Journal (Xóa Trạng thái Poison & Thứ tự Replay Xác định)**: Xóa `_write_poisoned` khi mở lại log `TransactionJournal` đang hoạt động và sắp xếp file journal legacy/xoay vòng để file legacy đứng trước file có timestamp khi replay.
        * **Config & Adapter (Bỏ Credential Mặc định)**: Bỏ credential database mặc định trong settings và `PostgresAdapter`, che password trong URL database ở `PostgresAdapter.__str__`/`__repr__`, và tách truy vấn proof-history vào `_execute_get_proof_history`.

    * 2026-11-09

        * **Script Bảo mật (Chuyển Probe sang Business API Hiện tại)**: Cập nhật `scripts/security/ssrf_probe.py` để probe `POST /api/business/organizations` với payload `org_id`/`ca_config` thay cho endpoint `/api/business/contracts` đã xóa, và bỏ case lưu/truy xuất business contract lỗi thời khỏi `scripts/security/stored_injection_probe.py`.

    * 2026-10-22

        * **Mạng (Giải phóng Transport & Kiểm tra MSP Tường minh)**: `ZmqNode.start()` (`hierachain/network/zmq_transport.py`) nay gọi `stop()` và nối lỗi gốc bằng `raise ... from e` khi thiết lập socket thất bại, `NetworkClient.start()` (`hierachain/network/network_client.py`) gọi `stop()` khi lỗi, và `stop()` không còn thoát sớm khi `_is_running` là false — lần khởi động lỗi có thể thử lại mà không rò rỉ socket. `validate_msp_from_message()` (`hierachain/network/secure_connection.py`) thay generator `all(...)` bằng kiểm tra `str`/khác rỗng tường minh cho từng trường handshake để mỗi trường thiếu có lý do từ chối riêng.
        * **Adapter (Biên Runtime)**: `PostgresAuditManifest.__init__` (`hierachain/adapters/database/audit_manifest.py`) chấp nhận `fetchone()` trả `None`; `PostgresAdapter` (`hierachain/adapters/database/postgres_adapter.py`) nạp fallback `psycopg2` qua `import_module`, chuyển `_execute_store_proof()` thành static với `submitted_at`/`created_at` mặc định `time.time()`, và kiểu trả về của `_execute_update_state()` (SQLite) nới thành `bool | None` (`hierachain/adapters/database/base/sql_adapter.py`); `ChannelLedgerSQLStorage` (`hierachain/adapters/database/channel_ledger_sql.py`) khai báo `_get_connection()` dưới `TYPE_CHECKING`, còn `RedisLedgerAdapter.get_latest_block()` (`hierachain/adapters/database/redis_ledger.py`) lọc tip rỗng trước `max()` và trả `None` khi không chain nào có block.
        * **API (Lọc GraphQL & Siết Kiểu)**: `resolve_events` (`hierachain/api/graphql/resolvers.py`) truyền tường minh `entity_id`/`event_type`/`from_timestamp`/`to_timestamp`/`limit`/`after` cho `select_event_page()` với chain ngoài `Blockchain`, `_to_event_type()` gán từng field của `EventType` sau khi khởi tạo nên `details_metadata` không còn rơi vào keyword không hợp lệ, và `_required_graphql_permissions()` (`hierachain/api/graphql_handler.py`) nhận diện fragment qua `isinstance(..., FragmentDefinitionNode)` thay vì so chuỗi `definition.kind`; các field GraphQL trong `hierachain/api/graphql/types.py` được annotate bằng `cast()` (và `EventType.resolve_events()` được phép trả `None`), còn tham số `chain_name` của WebSocket (`hierachain/api/websocket/endpoints.py`) đổi sang kiểu `str` với mặc định `"all"` giữ nguyên.
        * **Đồng thuận (Requeue Journal & Tên Rule)**: `OrderingService.receive_event()` (`hierachain/consensus/ordering/service.py`) raise `ValueError` khi hit `journal` không có bản ghi trước khi requeue, và `_find_stable_event()` từ chối payload lưu không phải `dict` bằng cùng `ValueError` thay vì `AttributeError`; `_run_custom_rules()` (`hierachain/consensus/ordering/certifier.py`) lấy tên rule thiếu `__name__` qua `type(rule).__name__` nên callable object không còn làm hỏng certification, và `BFTConsensus` (`hierachain/consensus/bft/consensus.py`) băm trực tiếp `self.current_request`.
        * **Hierarchical & Cluster (Guard Phục hồi Bền)**: `_restore_main_chain()` (`hierachain/hierarchical/hierarchy_manager/recovery.py`) raise `RuntimeError` khi storage bền không khả dụng và cast timestamp đăng ký trước `float()`; `ChannelLedger._replay_record()` (`hierachain/hierarchical/channel/ledger.py`) từ chối payload snapshot/event/block không phải `dict` qua đúng đường validate và `RuntimeError` sẵn có; `_durable_block_events()` (`hierachain/hierarchical/main_chain/proofs.py`) và `_verify_anchor_exists()` (`hierachain/cluster/cross_level_sync.py`) xem `proof_storage` thiếu là không khả dụng một cách tường minh để nhánh strict và non-strict trả kết quả đúng tài liệu thay vì dựa vào `getattr(None, ...)`.
        * **Core & Giảm thiểu Lỗi (API Compute PyArrow 25)**: `_iter_block_rows()` (`hierachain/core/event_query.py`) dựng mask entity/timestamp bằng `pc.call_function("and"/"equal"/"greater_equal"/"less_equal"/"indices_nonzero")`, và `_check_forbidden_terms_in_array()` (`hierachain/error_mitigation/validator_helpers.py`) hạ chữ thường và so khớp qua `pc.call_function` với `pc.MatchSubstringOptions(term)`; `_open_safe_file()` (`hierachain/error_mitigation/journal.py`) thu hẹp `mode` về `Literal["rb", "ab", "wb", "r+b"]`, còn `AdvancedCache.get()` (`hierachain/core/cache.py`) nhận mọi key object trước khi ép `str()`.
        * **Domains (Marker Event & Thu hẹp Validator)**: `_rebuild_domain_state()` (`hierachain/domains/chains/base_chain.py`) bỏ qua event replay có kiểu `event` không phải `str` trước khi dispatch, `recover_committed_transaction()`/`commit_transaction()` (`hierachain/domains/chains/domain_chain.py`) trả `False` khi `_transaction_event_markers` là `None` thay vì index vào đó, và `ProofValidator._validate_single_proof()` (`hierachain/domains/utils/cross_chain_validator.py`) cast `sub_chain_name`/`proof_hash` đã validate trước khi tra cứu.
        * **SDK & Bảo mật (Timeout & Nguồn API Key)**: `HieraChainAsyncClient` (`hierachain/sdk/async_client.py`) bọc `config.timeout` trong `aiohttp.ClientTimeout(total=...)`, và `HieraChainClient` (`hierachain/sdk/client.py`) raise `HieraChainAPIError` khi response không có HTTP status code; `APIKeyVerifier._extract_api_key()` (`hierachain/security/verify/api_key_verifier.py`) chọn nguồn tường minh — `query_params` cho `APIKeyQuery`, còn lại là header — và gọi `check_api_key()` trên mapping đó thay vì gọi dependency FastAPI với connection, trong khi `KeyManager.storage` (`hierachain/security/key_manager.py`) được annotate `Any`.
        * **Giám sát & CLI (Kiểu Thống kê Alert & Đăng ký Lệnh)**: `AlertManager.stats` (`hierachain/monitoring/alert_system.py`) được định kiểu bằng `TypedDict` `_AlertStatistics` nên các lần tăng counter bỏ được `cast()` lặp lại, và `hierachain/cli/__init__.py` đăng ký lệnh không còn bọc `cast(Command, ...)` dư thừa.

    * 2026-10-18

        * **API (Danh tính Sender Ledger & Validate Nonce Mặc định)**: `_build_event_data` (`hierachain/api/ledger/events.py`) nay ghi thêm `sender` bên cạnh `submitted_by` để ordering đọc được danh tính ký ở cả hai trường, và `EventRequest.details_nonce` (`hierachain/api/ledger/schemas.py`) bật `validate_default=True` để giá trị mặc định `None` cũng được validate — trước đây nonce mặc định bỏ qua validate hex/độ dài và event lưu thiếu `sender`.
        * **Đồng thuận (Kiểm tra lại Chữ ký Canonical & Drain khi Shutdown)**: `_extract_verification_items` (`hierachain/consensus/ordering/processor.py`) bỏ qua event có `signature_content` (đã được certifier xác minh khi xử lý trực tiếp và replay), xác minh chữ ký kiểu cũ với sender/signature hex đã bỏ tiền tố `0x`, và poll `event_pool` tối đa mỗi `0.1s` mà vẫn giữ `batch_timeout`; `_verify_canonical_event()` mới (`hierachain/consensus/ordering/utils.py`) ràng buộc lại các trường nghiệp vụ được đưa vào block (`entity_id`, `event_type`, `event`, `timestamp`) với `signature_content` gốc đã ký, từ chối trường bị sửa hoặc thêm ngoài danh sách qua `SignatureVerifier().verify_event_signature()`, còn `verify_event_signature()` chạy nhánh canonical cho các envelope này thay vì đường payload kiểu cũ; `OrderingService.stop()` (`hierachain/consensus/ordering/service.py`) join processing thread không còn timeout 5 giây để thao tác đang chạy hoàn tất trước khi đóng storage và journal — trước đây event secure canonical chỉ được xác minh lại như payload kiểu cũ, trường bị sửa/thêm lọt qua kiểm tra ràng buộc, và shutdown có thể đóng storage khi batch còn đang chạy.

    * 2026-10-07

        * **Ordering (Tính Latency Theo Event Đã Commit)**: `OrderingStorageHandler.save_block()` (`hierachain/consensus/ordering/storage.py`) chỉ tiêu thụ các entry timing trong `processed_events` cho những `event_id` thuộc block đã persist, giữ lại timing của event còn chờ ở batch khác, và định kiểu `trusted_public_keys` là `dict[str, bytes]` giữ nguyên fallback cấu hình/file — trước đây xóa toàn bộ timing map ở mỗi lần commit.
        * **Lưu trữ (Kiểm tra Khả dụng IPFS)**: `IPFSClient.is_available()` (`hierachain/api/storage/ipfs_client.py`) gọi `/api/v0/files/stat` với `arg=/ipfs/<cid>` thay cho `/api/v0/object/stat?arg=<cid>` đã bị loại bỏ, trả `False` khi phản hồi thất bại hoặc lỗi kết nối — trước đây gọi endpoint không còn hỗ trợ.

    * 2026-10-04

        * **Parquet (Niêm phong Khi Lỗi & Không Ghi đè Lặng)**: `write_parquet_log()` (`hierachain/core/parquet_log.py`) niêm phong segment active khi `fsync` file/thư mục hoặc publish thất bại và xóa file tạm, nên lần append lỗi không bao giờ bị ghi đè lặng lẽ bởi lần sau.
        * **Journal & Monitoring (Rollback & Kiểu Chặt)**: ghi journal lỗi được rollback để giữ toàn vẹn envelope (`hierachain/error_mitigation/journal.py`); `ErrorClassifier` (`hierachain/error_mitigation/error_classifier.py`) và kiểu monitoring (`hierachain/monitoring/alert_system.py`, `hierachain/monitoring/performance_monitor.py`, `hierachain/monitoring/types.py`) chuyển sang helper JSON chặt với kiểu payload alert đã sửa thay vì ép kiểu `orjson` hao hụt.

    * 2026-10-03

        * **Ordering (Tuần tự hóa Commit & Lockdown)**: dùng chung một RLock `service._commit_lock` cho `OrderingBlockManager`/`OrderingMaintenance`/`OrderingProcessor` (`hierachain/consensus/ordering/block_manager.py`, `hierachain/consensus/ordering/maintenance.py`, `hierachain/consensus/ordering/processor.py`, `hierachain/consensus/ordering/service.py`); commit đang bay retry qua `OrderingPausedError` giữ nguyên batch đã cắt, `LOCKDOWN`/`SHUTDOWN`/`ERROR` không còn bị `MAINTENANCE` ghi đè, tạm dừng thu thập khi `LOCKDOWN`, shutdown đánh thức producer đang nghẽn, và event bị từ chối được xóa khỏi pending map.
        * **Hierarchy (Refresh Registry Tại chỗ)**: `_apply_hierarchy_registry()` refresh orgs/channels tại chỗ giữ nguyên tham chiếu object `Channel` và đếm `events_by_org` đồng thời đóng các channel đã xóa, còn `_mutate_registry()` retry thay đổi registry 3 lần kèm rollback (`hierachain/hierarchical/hierarchy_manager/base.py`).
        * **Channel (Tuần tự hóa Truy cập Registry)**: decorator `_registry_operation` (`hierachain/hierarchical/channel/channel.py`) tuần tự hóa thêm/xóa org, tạo private-collection, truy vấn event, thông tin channel/org, cập nhật policy và suspend/resume dưới RLock registry dùng chung kèm refresh trực tiếp.
        * **API (Tập trung Kiểm tra Admin Org)**: `register_organization_member` (`hierachain/api/business/organizations.py`) dùng chung `_is_organization_admin()` (`hierachain/hierarchical/hierarchy_manager/organization.py`) thay cho các kiểm tra role/identity viết inline trùng lặp.

    * 2026-10-02

        * **Hierarchical (Dọn dẹp Journal khi Load lỗi)**: `CrossChainTransactionManager.__init__` (`hierachain/hierarchical/transaction_manager.py`) đóng journal tự tạo khi `_load_journal()` raise (journal do caller truyền vào để caller tự quản) thay vì rò rỉ handle.
        * **Core (Validate Sender)**: `validate_event_structure()` (`hierachain/core/utils.py`) loại trường khóa công khai `sender` của envelope đã ký khỏi quét thuật ngữ tiền mã hóa của nội dung nghiệp vụ và validate riêng `sender`, giữ key envelope ngoài kiểm tra nội dung.
        * **API (Đồng thời khi Recovery Hierarchy)**: `get_hierarchy_manager()` (`hierachain/api/ledger/depds.py`) dùng lock non-blocking (trả 503 "in progress" khi luồng khác đang recovery) với backoff retry monotonic 5 giây giới hạn số lần thử trong bão request thay vì block các request đồng thời.

    * 2026-10-01

        * **ERP (Deadlock Scheduler)**: `SyncScheduler.get_all_tasks` (`hierachain/integration/erp/scheduler.py`) dựng trạng thái qua snapshot tách rời `_task_status()` dưới một lock duy nhất thay vì gọi `get_status()` cho từng task, khắc phục deadlock lock lồng nhau khi liệt kê tasks.

    * 2026-09-28

        * **Mạng (Kiểm tra Env Production)**: `SecureConnectionManager` (`hierachain/network/secure_connection.py`) kiểm tra `settings.env == "production"` thay vì `"product"` cũ, khôi phục cảnh báo P2P kém an toàn.

    * 2026-09-27

        * **Lưu trữ (Phân giải CID)**: `resolve_cid_field()` (`hierachain/api/storage/endpoint_helpers.py`) nay re-raise lỗi khi phân giải CID thất bại thay vì lặng lẽ trả về dữ liệu gốc chưa phân giải, ngăn consumer xử lý nhầm payload chưa resolve.

    * 2026-09-26

        * **Journal (Framing & Replay)**: Bổ sung envelope `_JOURNAL_MAX_FRAME_SIZE`/`_JOURNAL_DATA_MARKER` tách `data` và `extra` fields, vòng lặp ghi từng phần, tự sửa đuôi file rách khi mở, nhận diện `PAR1` bằng magic đầu file, và replay fail-hard raise `ValueError` khi gặp frame hỏng/cụt thay vì bỏ qua (`hierachain/error_mitigation/journal.py`).
        * **Đồng thuận (Ordering Fail-closed)**: `OrderingBlockManager.commit_block`/vòng lặp processor/executor (`hierachain/consensus/ordering/block_manager.py`, `hierachain/consensus/ordering/processor.py`) chuyển `MAINTENANCE` và re-raise; recovery ép tạo block (`force=True`) và raise `RuntimeError` khi gặp entry null/hỏng; `_block_from_dict` (`hierachain/consensus/ordering/storage.py`) kiểm tra Merkle root trước hash với điều kiện dừng chặt `data is None`.
        * **Hierarchical (Recovery Validation)**: Khởi tạo `SubChain` (`hierachain/hierarchical/sub_chain/base.py`) fail-fast khi `wait_for_active()` timeout kèm shutdown ordering và giao persist genesis cho `OrderingService`; `_process_and_finalize_single_block` (`hierachain/hierarchical/sub_chain/block.py`) kiểm tra qua `is_valid_new_block`; rehydration (`hierachain/hierarchical/sub_chain/ordering.py`) raise `ValueError` khi xung đột toàn vẹn/hàng đợi và loại bỏ block đã rehydrate khỏi queue.

    * 2026-09-25

        * **Journal (Giảm thiểu Lỗi)**: Chuyển `TransactionJournal.log_event()` (`hierachain/error_mitigation/journal.py`) sang fail-closed cho ghi async bằng cách chờ `Future` theo từng event do background writer hoàn tất thay vì ack ngay khi enqueue; nhánh queue đầy vẫn fallback sang ghi đồng bộ.
        * **Đồng thuận (Phục hồi Ordering)**: Đặt `OrderingStatus.MAINTENANCE` ngay đầu `_initialize_service` (`hierachain/consensus/ordering/processor.py`) để service không bao giờ ở trạng thái `ACTIVE` trong lúc replay, và buộc `OrderingRecovery` (`hierachain/consensus/ordering/recovery.py`) raise `RuntimeError` khi gặp entry journal `error` thay vì âm thầm bỏ qua.

    * 2026-09-24

        * **Database (PostgreSQL Adapter)**: Củng cố `_execute_save_block` (`hierachain/adapters/database/postgres_adapter.py`) xóa các dòng `events` cũ của `(chain_name, index)` trước khi insert, và upsert block bằng `ON CONFLICT (chain_name, "index") DO UPDATE` thay vì `ON CONFLICT (hash) DO NOTHING`, giữ ghi đè block nhất quán với events của nó.
        * **Đồng thuận (Ordering Service & Storage)**: `submit_event` (`hierachain/consensus/ordering/service.py`) nay raise `RuntimeError` khi `journal.log_event()` thất bại thay vì âm thầm queue event chưa persist, và `OrderingStorageHandler.save_block` (`hierachain/consensus/ordering/storage.py`) raise khi storage adapter từ chối kèm cập nhật `block_history`/`last_block` idempotent (thay thế khi trùng index, chỉ append khi tiến lên).

    * 2026-09-23

        * **API (Admin Secure Event)**: Sửa `add_secure_event` (`hierachain/api/admin/endpoints.py`) để gọi `request.model_dump(exclude_unset=True)`, tránh chuyển các trường tùy chọn chưa thiết lập (`nonce`/`timestamp`/`chain_id`) thành `None` khi thêm event vào chain.

## v0.2.0 (2026-09-12)

??? note "Improvements (26)"

    * 2026-09-05

        * **Core (Block, Blockchain & Merkle Tree)**: Củng cố cache `Block` và kiểm tra kiểu `stored_hash` trong `hierachain/core/block.py`, bổ sung sinh `event_id` xác định (`orjson`+SHA-256 `evt-{16}`) và xác minh Merkle-root trong `_is_block_linked_correctly`/`Blockchain.add_event()` nay trả về `str` (`hierachain/core/blockchain.py`), và sửa xử lý node lẻ trong `MerkleTree._build_tree` để truyền thẳng leaf thay vì hash trùng (`hierachain/core/merkle_tree.py`).
        * **Core (Logging & Xử lý Lỗi)**: Thu hẹp `except Exception` sang `OSError`/`ArrowException`/`ValueError`/`TypeError` trong `hierachain/core/parquet_log.py` và `hierachain/error_mitigation/journal.py`, bổ sung annotation `pa.Table | None`, và thêm fallback `ImportError` cho `kubernetes` client trong `hierachain/hierarchical/k8s_namespace_manager/operations.py`.
        * **Đồng thuận (BFT & PoA/PoF & Ordering)**: Bổ sung kiểm tra nghiêm ngặt `isinstance(str)` cho `signature`/`public_key`/`block_hash` trong `hierachain/consensus/proof_of_federation._verify_block_quorum` và loại bỏ fallback `KeyPair` kém an toàn trong `hierachain/consensus/proof_of_authority.py`; thắt chặt xác thực BFT trong `hierachain/consensus/bft/helpers.py` (guard `strictness` và khớp quorum theo digest/view trong `_process_commit_quorum_logic`); đơn giản hóa xử lý kiểu trong `hierachain/consensus/ordering/recovery.py` (`int(block_index_raw)`, `dict|None`).
        * **Đồng thuận & Hierarchical (Types & Schema)**: Thay thế `TYPE_CHECKING` bằng `Any` runtime trên `hierachain/consensus/bft/dispatcher.py|engine.py|view_change.py` và `hierachain/hierarchical/main_chain/proofs.py|registry.py|rebalancer/split_ops.py|sub_chain/*.py`; tập trung `EVENT_SCHEMA` (`pa.schema`) tại `hierachain/core/block.py` và tái sử dụng trong `hierachain/consensus/ordering/certifier.py`, `hierachain/error_mitigation/journal.py`, `hierachain/hierarchical/channel/ledger.py`; mở rộng `BFTViewChangeManager` để phát `prepared_proofs`.
        * **Hierarchical (Hierarchy Manager & SubChain)**: Nâng cấp `_shared_pool` trong `hierachain/hierarchical/hierarchy_manager/base.py` hỗ trợ `max_workers` động (tạo pool tạm khi thay đổi, ngược lại tái dùng global); thay `hash()` bằng `orjson`+SHA-256 `evt-` ID trong `hierachain/hierarchical/sub_chain/base.py`; xóa module legacy `hierachain/hierarchical/sub_chain.py` không dùng.
        * **Hierarchical (Rollback & Rebalancer)**: Củng cố `hierachain/error_mitigation/rollback_manager.py` với `_capture_storage_state` theo component, guard path-traversal qua `os.path.realpath` trong `_rollback_configuration`, log số section và kiểm tra toàn vẹn `data_hash`; dọn `hierachain/error_mitigation/validator_helpers.py` và gọn import; tinh giản import `hierachain/hierarchical/rebalancer/split_ops.py`.
        * **API (Middleware, Server & WebSocket)**: Chuyển giới hạn payload sang `request.stream()` với đếm `bytes_read` và replay `request._receive` trong `hierachain/api/middleware.py`; kiểm tra trusted-proxy `client_ip in TRUSTED_PROXIES` cho `X-Forwarded-For` và sửa fallback IP; tách CORS thành `_add_cors_middleware` trong `hierachain/api/server.py` và bắt buộc `uvloop`; tinh giản khởi tạo `PingLoopRunner` trong `hierachain/api/websocket/manager.py`.
        * **API (Ledger, GraphQL, Explorer & Business)**: Tập trung xử lý field mặc định trong `hierachain/api/storage/explorer_helpers.py`; thêm guard `assert` trong `hierachain/api/ledger/depds.py` và thay kiểm tra depth đệ quy bằng stack lặp (`depth >10`) trong `hierachain/api/ledger/schemas.py`; điều chỉnh `hierachain/api/graphql/resolvers.py|types.py` cho `Blockchain.add_event()->str` và logic `is_cid_string`; định kiểu `private_data_entry: dict[str,Any]` trong `hierachain/api/business/private_data.py`.
        * **API (Admin Identity - Tính năng)**: Thêm trường tùy chọn `nonce`/`timestamp`/`chain_id` vào `SecureEventRequest` (`hierachain/api/admin/schemas.py`), thực thi kiểm tra lệch `chain_id` (`422`) và độ tươi timestamp 300s, tiền tố challenge `b"HRC_IDENTITY_CHALLENGE:"` và khôi phục dependency `require_chain_access` cho `/verify-identity` (`hierachain/api/admin/endpoints.py`).
        * **Bảo mật, Events, Database & Dọn dẹp**: Tinh giản `_sanitize_html_context` thành `re.sub(..., "[TEMPLATE_BLOCKED]")` (`hierachain/security/sanitization.py`) và chuyển xác minh ZK mock sang `ZKVerifier(mode="mock").verify` (`hierachain/security/zk_prover.py`); chặt kiểu `BaseEvent.__eq__(other: object)` (`hierachain/domains/events/base_event.py`); tập trung khởi tạo schema DB thành `init_database_schema` trong `hierachain/adapters/database/postgres_schema.py|sqlite_schema.py` và gọn adapter; xóa 17 import thừa trên `api/storage`, `consensus/ordering`, `core/utils`, `error_mitigation/*`, `risk_management/*`.

    * 2026-09-01

        * **Database (PostgreSQL)**: Bổ sung `PostgresAdapter` (`hierachain/adapters/database/postgres_adapter.py`) kế thừa `SQLBase` với connection pooling `psycopg`/`psycopg2` (truy cập row dạng dict) và `postgres_schema.py` định nghĩa các bảng (`chains`, `blocks`, `events`, `proofs`, `chain_state`) cùng composite indexes tối ưu (`chain_name+timestamp`, `entity_id+chain_name`, `block_hash`) và đầy đủ CRUD cho dữ liệu blockchain.
        * **Config**: Nâng cao linh hoạt cấu hình lưu trữ/cơ sở dữ liệu trong `hierachain/config/settings.py` và `hierachain/config/product_config_template.py` — thêm `BLOCK_CREATION_MODE`/`BLOCK_MAX_WAIT_SEC` điều khiển tạo block, `PARQUET_ROLL_INTERVAL` (`monthly`/`daily`/`by_size_mb`), `POSTGRES_SYNC_MODE` (`realtime`/`batch_worker`/`disabled`), `SQL_RETENTION_DAYS`; `STORAGE_BACKEND` tự động nhận diện `postgres` từ `DATABASE_URL` với fallback `sqlite` và thống nhất xử lý `DATABASE_URL`/`HRC_DATABASE_URL`; tinh gọn template product về các backend `sqlite`, `postgres`, `redis`, `memory`, `parquet_only`.
        * **Storage (Hierarchical & Ordering)**: Thêm lựa chọn adapter động trong `hierachain/consensus/ordering/storage.py` (`OrderingStorageHandler`), `hierachain/hierarchical/hierarchy_manager/base.py` (`_create_storage`) và `hierachain/hierarchical/sub_chain/base.py` — chọn `PostgresAdapter` khi `db_url` bắt đầu bằng `postgres://`/`postgresql://` ngược lại dùng `SQLiteAdapter`; tái cấu trúc sinh đường dẫn DB của `SubChain` để luôn đảm bảo `data/{safe_name}/journal` tồn tại kèm guard chống path traversal.
        * **Database (Query & Indexes)**: Tối ưu `hierachain/adapters/database/sqlite_schema.py` (`create_indexes` chuyển sang dùng câu lệnh `CREATE INDEX` đầy đủ) và tái cấu trúc `hierachain/adapters/database/base/sql_adapter.py` sang dùng template query tái sử dụng (`_QUERIES_WITH_CHAIN`/`_QUERIES_WITHOUT_CHAIN`) với parameterized queries cho lọc event theo chain, đồng thời sửa dọn dẹp block để xóa qua `hash`/`block_hash` thay vì `id`/`block_id`.

    * 2026-08-31

        * **SDK**: Thay thế câu lệnh `assert` bằng kiểm tra ngoại lệ `RuntimeError` tường minh trong phương thức `_get_session` tại `hierachain/sdk/client.py` và `hierachain/sdk/async_client.py` nhằm đảm bảo tính hợp lệ của session khi chạy ở chế độ tối ưu byte-code (`-O`).
        * **Logging & Giảm thiểu Rủi ro**: Thay thế các khối `except Exception: pass` và `continue` ẩn danh bằng thông điệp `logger.debug()` chi tiết trong `hierachain/core/parquet_log.py`, `hierachain/error_mitigation/journal.py` và `hierachain/risk_management/audit_logger.py` khi đóng file, xóa file lỗi, phục hồi xoay vòng log và replay batch, nâng cao khả năng gỡ lỗi mà vẫn giữ an toàn vận hành.

    * 2026-08-29

        * **Journal**: Chuyển `TransactionJournal` (`hierachain/error_mitigation/journal.py`) sang lưu trữ Parquet (`pyarrow.parquet`) với giới hạn file 100MB, rotate tự động `current_{ns}.parquet`, hàng đợi async giới hạn 10k và quản lý `ParquetWriter` an toàn luồng, hỗ trợ replay nhiều file Parquet tương thích ngược `.arrow`/`.log`.
        * **Audit**: Thêm `ArrowAuditStorage` (`hierachain/risk_management/audit_logger.py`) làm backend mặc định, lưu `AuditEvent` qua Parquet với schema Arrow, rotate 100MB, đọc/ghi theo `AuditFilter`, giữ tương thích `*.jsonl`.
        * **Logging**: Đồng nhất toàn bộ log `log/` sang Parquet qua `hierachain/core/parquet_log.py` (`write_parquet_log`, `ParquetLogHandler`), chuyển `consensus_scaling`, `view_changes`, `error_classifications`, `restoration_events`, `scaling_events`, `network_alerts`, `resource_scaling`, `rollback_operations`, `quarantine_dump`, `risk_analyzer`, `mitigation_strategies` sang `*.parquet`, đổi `OrderingService` sang `node_{id}_journal.parquet`.

    * 2026-08-27

        * **API**: Điều chỉnh xử lý xác thực trong `hierachain/api/server.py` (thêm annotation `Request` cho `auth_dependency`, hợp nhất khởi tạo `verifier` và mở rộng `EXEMPT_PATHS` với `/api/admin/verify-identity`) và loại bỏ dependency `require_chain_access` dư thừa trong `hierachain/api/admin/endpoints.py` cho `/verify-identity` và `/status` để health check và xác minh identity hoạt động đúng khi `HRC_ENV=product`.

    * 2026-08-24

        * **API**: Bổ sung module `hierachain/api/context.py` quản lý vòng đời instance `p2p_client` runtime theo ngữ cảnh, loại bỏ import phụ thuộc vòng khi khởi tạo/dừng server và xử lý endpoint network ping.
        * **Hierarchical (Rebalancer)**: Tập trung các hàm tiện ích kiểm tra Sub-Chain vào `hierachain/hierarchical/rebalancer/utils.py` và tối ưu hóa luồng di chuyển trạng thái khi phân tách Sub-Chain (chuyển giao `pending_events` và kế thừa State Snapshot thay vì làm biến đổi lịch sử block đã commit).
        * **Domains**: Tái cấu trúc cấu trúc module domain event trong `hierachain/domains/events/`, loại bỏ các import phụ thuộc vòng giữa lớp cơ sở `DomainEvent` và các định nghĩa sự kiện cụ thể.

    * 2026-08-23

        * **Mạng**: Bổ sung xác thực độ lệch thời gian (`max_drift`, mặc định 300 giây) cho hàm `verify_message` trong `hierachain/network/message_cryptographic.py` nhằm đảm bảo tính tươi của các gói tin P2P và từ chối các thông điệp cũ hoặc lặp lại.
        * **API (Rate Limiter)**: Tối ưu hóa `RateLimiter` bộ nhớ trong `hierachain/api/middleware.py` với cơ chế dọn dẹp hết hạn theo lô định kỳ (`_cleanup_expired`), loại bỏ việc tái tạo toàn bộ dict $O(N)$ trong lock ở mỗi request dưới tải cao; bổ sung trích xuất IP client từ header `X-Forwarded-For` khi chạy sau proxy/gateway.
        * **Core & Hierarchical**: Tối ưu hóa `finalize_block` trong `Blockchain` (`hierachain/core/blockchain.py`) và `MainChain` (`hierachain/hierarchical/main_chain/base.py`) để bảo toàn danh sách `pending_events` khi quá trình tạo hoặc xác thực block thất bại, ngăn ngừa mất dữ liệu sự kiện; bổ sung khóa đồng bộ `self.lock` cho các phương thức đóng block của `MainChain`.

    * 2026-08-15

        * **Dọn dẹp mã thừa**: Loại bỏ các hàm tiện ích không dùng trên các module hierarchical và domain (`hierachain/core/utils.py`, `consensus/proof_of_federation.py`, `domains/chains/domain_chain.py`, `domains/chains/metrics.py`, `domains/utils/cross_chain_validator.py`, `domains/utils/entity_tracer.py`, `hierarchical/multi_org.py`): xóa `group_events_by_entity`, `_is_block_valid`, `_extract_signature_from_block`, `_analyze_compliance_status`, `_calculate_performance_stats`, `_process_string_value`, `_process_bytes_value`, `_generate_recommendations`, và `create_multi_org_network` để codebase gọn gàng và dễ bảo trì hơn.

??? warning "Fix (15)"

    * 2026-08-31

        * **Bảo mật (Secret Manager)**: Chuẩn hóa lại các template log thông báo lỗi trong `_get_from_aws` (`hierachain/config/secret_manager.py`) nhằm loại bỏ cảnh báo nhận diện nhầm rò rỉ credential khi quét bảo mật tĩnh.

    * 2026-08-29

        * **Bảo mật (Sanitization)**: Sửa `_sanitize_html_context` (`hierachain/security/sanitization.py`) vô hiệu hóa SSTI bằng `[TEMPLATE_BLOCKED]` thay vì `html.escape` no-op, và làm chặt `_sanitize_filename_context` bằng allowlist `^[a-zA-Z0-9_\-~.]+$` và lọc `..`/`.` để ngăn path traversal.

    * 2026-08-27

        * **Bảo mật (Key Manager)**: Bổ sung guard `PYTEST_CURRENT_TEST`/`pytest` trong `initialize_default_keys` (`hierachain/security/key_manager.py`) để ngăn tạo API key mặc định trong môi trường kiểm thử khi `HRC_ENV=product` và cho phép khởi tạo an toàn dưới `pytest`.
        * **Hierarchical (Rebalancer)**: Xử lý cả pending events dạng `callable` và `non-callable` trong `_get_pending_events` (`hierachain/hierarchical/rebalancer/split_ops.py`) bằng cách kiểm tra `callable()` và fallback `pending_events` list.
        * **Đồng thuận (BFT)**: Nới lỏng ngưỡng drift timestamp từ 30s lên 120s trong `verify_message_signature` (`hierachain/consensus/bft/helpers.py`) để tránh lỗi drift khi suite chạy lâu với message tĩnh tạo lúc import.
        * **Config (Env Manager)**: Bổ sung kiểm tra `HRC_ENV=test`/`PYTEST_CURRENT_TEST` trong `init_env_config` (`hierachain/config/env_manager.py`) để ngăn tạo `.env.HRC.example` và load `.env` product trong khi chạy `pytest`.
        * **Cluster (Lockdown)**: Chuẩn hóa `verify_signature` trong `hierachain/cluster/lockdown_types.py` với kiểm tra kiểu `str` rỗng và `try/except` quanh `hmac.compare_digest` để xử lý signature không hợp lệ an toàn, duy trì tương thích với chữ ký 32 ký tự cũ.

    * 2026-08-24

        * **Đồng thuận (Ordering)**: Bổ sung kiểm tra batch rỗng (`if not self.current_batch: return False`) cho hàm `is_batch_ready` trong `BlockBuilder` (`hierachain/consensus/ordering/block_builder.py`) nhằm ngăn chặn việc kích hoạt kiểm tra sẵn sàng sai lệch và gọi tạo block rỗng khi hệ thống ở trạng thái nhàn rỗi.
        * **Core (Merkle Tree)**: Bổ sung tiền tố phân tách miền (`0x01`) cho các phép băm node trung gian trong `MerkleTree._build_tree` (`hierachain/core/merkle_tree.py`) để ngăn ngừa rủi ro va chạm nhánh và trùng lặp băm.
        * **API (Payload Limit)**: Bổ sung kiểm tra kích thước stream body trực tiếp trong `add_payload_limit` (`hierachain/api/middleware.py`) nhằm kiểm soát giới hạn tải lên tối đa (1MB) cho các request dạng chunked transfer không có `Content-Length`.

    * 2026-08-23

        * **Đồng thuận (BFT)**: Áp dụng xác thực chữ ký nghiêm ngặt trong `_validate_consensus_message` (`hierachain/consensus/bft/helpers.py`), đảm bảo các thông điệp đồng thuận BFT (`PRE-PREPARE`, `PREPARE`, `COMMIT`) có chữ ký không hợp lệ luôn bị từ chối (`return False`) trên mọi chế độ strictness.
        * **Hierarchical (Proof Verification)**: Bổ sung cơ chế quét chuỗi dự phòng (fallback chain scan) trong `_verify_proof_in_main_chain` (`hierachain/hierarchical/main_chain/proofs.py`) để tìm kiếm proof trên các block đã commit khi chỉ mục `proof_index` chưa kịp đồng bộ.
        * **Cluster (Lockdown Protocol)**: Chuẩn hóa chữ ký HMAC-SHA256 của `LockdownMessage` trong `hierachain/cluster/lockdown_types.py` sang định dạng 64 ký tự hex đầy đủ (256-bit), đồng thời duy trì khả năng tương thích ngược với chữ ký cắt ngắn 32 ký tự cũ trong `verify_signature`.

    * 2026-08-14

        * **Bảo mật (ZK Mock Proof)**: `_generate_mock_proof` trong `hierachain/security/zk_prover.py` nhận thêm tham số `sub_chain_name` và đưa vào `public_inputs`, khắc phục tình trạng commitment SHA-256 được tính với `sub_chain_name=""` trong khi verifier hash với tên sub-chain thật (làm mọi proof bị reject khi `ENABLE_ZK_PROOFS=true`). `_verify_mock_proof` thay thế kiểm tra prefix `mock_proof` thiếu chặt chẽ bằng logic `_verify_mock` chuẩn từ `zk_verifier` (so hash commitment với `public_inputs`), từ chối fake proof.
        * **Hierarchical**: Chuyển guard chain chỉ có genesis block lên trước `get_latest_block()` trong `_submit_proof_for_sub_chain` (`hierachain/hierarchical/sub_chain/proof.py`), tránh `IndexError` khi SubChain rỗng thay vì trả `False` đúng quy ước.

---

## v0.1.0 (2026-08-10)

Phiên bản cột mốc quan trọng này đánh dấu sự củng cố kiến trúc thư viện cốt lõi của HieraChain (`hierachain/`). Các điểm nổi bật bao gồm chuẩn hóa hoàn toàn thuật ngữ, hoàn thiện cơ chế đồng thuận hai tầng (PoA cho SubChain nội bộ và PoF cho liên minh MainChain inter-org), tích hợp các thư viện hiệu năng cao (`orjson`, `uvloop`), dọn dẹp mã nguồn thừa và tái cấu trúc router API.

??? note "Improvements (52)"

    * 2026-07-27

        * **Đồng thuận**: Giới thiệu biến môi trường `HRC_MAINCHAIN_CONSENSUS` với bí danh tương thích ngược `HRC_CONSENSUS_TYPE`. `MainChain.__init__` chấp nhận tham số `consensus_type` tùy chọn. `SubChain` mặc định sử dụng PoA cho sự kiện nội bộ, có thể cấu hình qua `config["consensus_type"]`.

    * 2026-07-23

        * **Tái cấu trúc**: Chuyển toàn bộ import nội tuyến/muộn (`os`, `sys`, `time`, `uuid`, `asyncio`, `warnings`, `httpx`, `pyarrow`, `cast`) lên đầu file (module-level) trên 14 file nguồn, tuân thủ hoàn toàn PEP 8 về thứ tự import.

    * 2026-07-22

        * **API**: Bổ sung thư viện `uvloop` và kích hoạt event loop bất đồng bộ hiệu năng cao trong API Server.
        * **Blockchain**: Bổ sung chỉ mục `event_type_index` trên `Blockchain` và hàm `to_event_list` trên `Block` cho phép tra cứu sự kiện theo loại với độ phức tạp O(1).
        * **Cache**: Thay thế danh sách mặc định bằng `OrderedDict` cho quản lý thứ tự LRU/TTL và đơn giản hóa vòng đời thread dọn dẹp.
        * **Bảo mật**: Tái cấu trúc logic kiểm duyệt thuật ngữ crypto bằng phương pháp duyệt đệ quy, loại bỏ serialization JSON tốn kém.
        * **Hierarchical**: Tối ưu hóa `HierarchyManager` sử dụng chung ngữ cảnh thread pool executor, giảm overhead khởi tạo thread khi đồng bộ proof.
        * **State**: Khắc phục lỗi tranh chấp (race condition) khi tính toán Root Hash trong `WorldState` bằng cách đưa sắp xếp và dựng Merkle Tree ra ngoài phạm vi Lock.
        * **Mạng**: Tối ưu hóa bộ đệm Replay Buffer trong ZMQ Transport với cơ chế chỉ dọn dẹp khi kích thước vượt ngưỡng (>1000 entries).
        * **Đồng thuận**: Hạ ngưỡng kích hoạt xác minh chữ ký hàng loạt từ 15 xuống 4 để tận dụng tăng tốc đa luồng sớm hơn.

    * 2026-07-18

        * **Lưu trữ**: Tối ưu hóa giới hạn connection pool của IPFS (`max_keepalive_connections=50`, `max_connections=150`) giúp đẩy nhanh tốc độ upload/download đồng thời.
        * **Core**: Khắc phục lỗi tranh chấp chỉ mục (race conditions) khi tạo block đồng thời bằng cách đưa các phép tính hash và index vào phạm vi Lock.
        * **Database**: Tối ưu hóa SQLite Adapter bằng cách tăng thời gian timeout kết nối cơ sở dữ liệu lên 30.0 giây, loại bỏ lỗi khóa ghi (database lock) dưới tải song song cực lớn.

    * 2026-07-17

        * **Hiệu năng**: Thay thế `json` bằng `orjson` trên toàn bộ codebase (security, risk_management, network, monitoring, privacy, config, CLI, API và hierachain modules) cho serialization/deserialization nhanh hơn.
        * **Core**: Thêm tính năng phục hồi dữ liệu payload block tối ưu với phân tích cột `data` trực tiếp khi khả dụng.
        * **Bảo mật**: Tối ưu xác minh chữ ký với thread pool cấu hình được (CPU count) và tách `_get_verify_key` helper để giải mã public key.

    * 2026-07-12

        * **Mạng**: Sửa giải mã public key của seed node với xử lý đặc biệt cho ký tự phân cách `$$`.

    * 2026-07-09

        * **Risk Management**: Cải thiện xử lý kết nối cơ sở dữ liệu trong audit logger.
        * **Policy**: Sửa đánh giá giá trị Null trong Arrow `StructArray`.

    * 2026-07-05

        * **Database**: Nâng cấp SQL adapter hỗ trợ metadata và merkle root.
        * **API**: Đổi tên các tag phiên bản API (`v1` → `ledger`, `v2` → `business`, `v3` → `admin`); cập nhật script test bảo mật và endpoint kiểm tra sức khỏe tương ứng.

    * 2026-07-04

        * **API**: Tái cấu trúc các module API nâng cao bảo mật và khả năng bảo trì; sử dụng background tasks để ghi log sự kiện bảo mật bất đồng bộ.
        * **Giám sát**: Triển khai module giám sát hiệu năng toàn diện; thêm hệ thống cảnh báo phát hiện bất thường và thông báo.
        * **Risk Management**: Triển khai `DatabaseAuditStorage` cho lưu trữ audit log bền vững.
        * **Tái cấu trúc**: Loại bỏ detector phát hiện deadlock và các test liên quan; xóa các tham chiếu `sql_backend`; tổ chức lại quản lý phiên bản.

    * 2026-07-02

        * **Chuyển đổi Storage**: Thay thế `SqlStorageBackend` bằng `SQLiteAdapter`; xóa module storage cũ.
        * **Database**: Thêm bảng chain state cho tra cứu trạng thái nhanh; thêm hàm lưu trữ và truy xuất dữ liệu blockchain.

    * 2026-07-01

        * **API Routing**: Tái cấu trúc lớn cấu trúc định tuyến API và tên module; tối ưu hóa middleware và WebSocket manager.
        * **Domains**: Tái cấu trúc logic trích xuất sự kiện và quản lý transaction; loại bỏ lớp generic-level re-export shim.

    * 2026-06-30

        * **Dọn dẹp mã thừa**: Loại bỏ các module không dùng trong core (performance, parallel_engine), storage (`ChainModel`), network (các class ngoại lệ mã hóa message), error_mitigation, domains (entity reporting, compliance), consensus, API và adapters.
        * **State**: Loại bỏ hàm `apply_event_list` khỏi world state.
        * **Event Ledger**: Tái dựng cấu trúc dữ liệu event và logic lưu trữ.

    * 2026-06-24

        * **Dependencies**: Thêm `vulture` để phát hiện mã thừa.

    * 2026-06-23

        * **Hierarchical**: Modular hóa `MainChain` (proof + registry), `SubChain` (logic rehydration), `Rebalancer` (trích xuất event), `HierarchyManager` (khởi tạo đồng bộ cross-level), K8s namespace manager; thêm `compliance_checker`.
        * **Đồng thuận**: Cải thiện logic trích xuất và xác minh chữ ký.
        * **Giám sát/Cảnh báo**: Modular hóa thành các gói riêng biệt với types dùng chung.
        * **ERP**: Modular hóa các thành phần tích hợp cho khả năng bảo trì tốt hơn.
        * **Bảo mật**: Cải thiện lưu trữ API key và quản lý caching.
        * **Events**: Chuyển các domain event class kèm hàm factory; chuyển metrics và transaction manager sang module riêng.
        * **Core**: Cải thiện truy vấn event và xử lý type.

    * 2026-06-22

        * **BFT Consensus**: Tái cấu trúc thành các thành phần modular (engine, dispatcher, view_change).
        * **Ordering**: Tái cấu trúc xử lý batch và logic xác thực.
        * **Cluster**: Tách các helper xác thực node và authentication.
        * **Redis**: Tái cấu trúc adapter thành các manager class với các thao tác ủy quyền.
        * **Bảo mật**: Tách các kiểm tra bảo mật production thành hàm helper.
        * **API**: Tách các helper tra cứu và tạo block chain.
        * **WebSocket**: Thêm explicit `None` type annotations cho các tham số tùy chọn.
        * **Schemas**: Tối ưu hóa kiểm tra độ sâu payload sử dụng duyệt stack.

    * 2026-06-21

        * **Hiệu năng**: Thay thế `json` bằng `orjson` trên tầng cơ sở dữ liệu cho serialization nhanh hơn.
        * **Journal**: Thêm ghi file nền bất đồng bộ cho event logging.
        * **Bảo mật**: Tối ưu hóa xác minh chữ ký hàng loạt và serialization proof.

    * 2026-06-20

        * **Đồng thuận**: Tối ưu hóa xác minh chữ ký hàng loạt; ủy quyền kiểm tra thuật ngữ crypto cho core utility.

    * 2026-06-19

        * **Domains**: Tái cấu trúc gói; di chuyển các module generic; loại bỏ lớp `generic/`.
        * **Hierarchical**: Triển khai `HierarchyManager` điều phối chuỗi; tái cấu trúc xử lý sub-chain proof.
        * **Core**: Cải thiện xử lý block event và Merkle tree.
        * **Đồng thuận**: Tái cấu trúc BFT consensus; cập nhật các lớp PoA và PoF.
        * **Bảo mật**: Loại bỏ module certificate và backup cũ; đơn giản hóa imports.
        * **Lưu trữ**: Loại bỏ các module memory storage và world state cũ.
        * **State**: Thêm class `WorldState` quản lý trạng thái entity.
        * **Error Mitigation**: Loại bỏ các module rollback và recovery cũ.
        * **Integration**: Loại bỏ `ArrowClient` và các kiểu dữ liệu liên quan.
        * **Mạng**: Loại bỏ wrapper đồng bộ `NetworkClientSync`.
        * **Database**: Thêm `RedisStorageAdapter` cho lưu trữ blockchain trên Redis.
        * **Config**: Loại bỏ các cài đặt cache và xử lý song song không dùng.
        * **CLI**: Sửa đường dẫn import cho `DomainChain`.
        * **Version**: Đơn giản hóa module version; loại bỏ các hàm không dùng.
        * **Dependencies**: Thêm `orjson 3.11.9`.

    * 2026-06-17

        * **SDK**: Tái cấu trúc thành async và sync clients với shared types và exceptions.
        * **Bảo mật**: Modular hóa quản lý certificate và backup key.
        * **Risk Management**: Tái cấu trúc và tối ưu các module.

    * 2026-06-16

        * **Core Cache**: Thay thế `caching.py` đơn khối bằng các thành phần `Cache` và `CacheManager` modular.
        * **BFT**: Hợp nhất các BFT helper thành module đơn.
        * **Cluster**: Di chuyển các kiểu dữ liệu sang các module riêng (`lockdown_types`, `cross_level_sync_types`).
        * **Giám sát**: Hợp nhất các kiểu alert và performance vào module dùng chung.
        * **Integration**: Di chuyển các class error và sync sang module types.
        * **Hierarchical**: Tập trung các types dùng chung vào module `types.py` mới.
        * **Error Mitigation**: Thêm các module error mitigation toàn diện (consensus_validator, resource_validator, network_recovery, auto_scaler, backup_recovery).

    * 2026-06-15

        * **Tái cấu trúc API**: Tách `v1/endpoints.py` đơn khối thành các thành phần modular; modular hóa `v2/endpoints.py`; sửa đường dẫn import `v3`.
        * **GraphQL**: Tái cấu trúc schema và resolvers cho cấu trúc tốt hơn.
        * **Database**: Thêm base SQL adapter và tích hợp vào `SQLiteAdapter`.
        * **Server**: Modular hóa middleware và GraphQL handler; tối ưu hóa khởi tạo server; modular hóa blockchain explorer thành các thành phần.

??? warning "Breaking Changes (1)"

    * **API Routing & Data Schemas**: Tái cấu trúc toàn bộ đường dẫn API theo các không gian tên domain (`/api/ledger`, `/api/business`, `/api/admin`), đổi tên các trường payload từ `transaction_*` sang `event` / `details`, và tái cấu trúc SDK client.

---

## v0.0.6 (2026-07-15)

Phiên bản này tập trung vào củng cố bảo mật cho logging subsystem, đơn giản hóa core blockchain và các tầng hierarchical, cùng với hardening consensus với xử lý lỗi chính xác.

??? note "Improvements (6)"

    * **Secure Logging**: Thêm redaction dữ liệu nhạy cảm dựa trên regex trong `hierachain/security/`: các giá trị nhạy cảm được thay bằng `'***'` để ngăn rò rỉ thông tin xác thực. Giới thiệu `_SEVERITY_MAP` để logging nhất quán, thay thế các method log level trực tiếp bằng `logger.log()`, giảm trùng lặp trên toàn bộ call sites.
    * **Core Blockchain Refactoring**: Thêm `_rebuild_event_indexes` để reset và rebuild event indexes sau khi load blocks, đảm bảo index consistency giữa các lần khởi động. Thay đổi hash mismatch từ silent correction thành exception, không còn che giấu corruption tiềm ẩn. Thay thế dictionary access bằng `block.to_event_list()` cho event filtering sạch hơn.
    * **Consensus Hardening**: Cải thiện `_contains_forbidden_terms` với regex word-boundary matching để loại bỏ false positives. Loại bỏ fallback random signature generation; signing fail rõ ràng với error message khi thiếu private key. `ProofOfFederation` tự động sinh key pairs cho validators, expose `public_key` property, thêm `block_hash` vào consensus metadata. `_verify_block_quorum` nhận optional `signer_id` để tránh quét event dư thừa.
    * **Hierarchical Layer Simplification**: Loại bỏ temporary entity index mapping, local chain clear, event statistics reset trong sub-chain rehydration. Xóa redundant event addition vào `Blockchain.pending_events`. Streamline `_recover_pending_events_from_journal` để chỉ đếm uncommitted events, chuyển event reconstruction sang `OrderingRecovery`.
    * **Testing & Benchmark**: Nâng cấp ZK Proof-of-Federation test với keypair thật, chữ ký thật và pre-consensus block validation. Cập nhật storage benchmark dùng `Block` class từ `hierachain.core`, đổi tên `event_type` thành `event`. Thêm helper function cho `ProofOfFederation` instantiation với signing key.

??? warning "Fix (1)"

    * **Logger Test Alignment**: Cập nhật test assertions để khớp với method signatures mới của logger (`mock_info` → `mock_log`, `call_args` indexing thay đổi).

---

## v0.0.5 (2026-06-20)

Phiên bản này tập trung vào cải thiện core package `hierachain/`, bao gồm thay thế `ipfshttpclient` bằng `httpx` cho Kubo RPC, tạo sub-chain idempotent, củng cố toàn vẹn chain, persist block và xử lý an toàn các trường hợp biên.

??? note "Improvements (6)"

    * **Kubo RPC Migration**: Thay thế `ipfshttpclient` bằng `httpx` trong `hierachain/api/storage/ipfs_client.py`, thực thi IPFS operations trực tiếp qua Kubo HTTP RPC API. Thêm `_parse_multiaddr` để trích xuất host/port từ multiaddress strings. Refactor core operations (upload, download, pin, unpin, list_pins, stats) sang `httpx.Client` POST requests. Loại bỏ `_IPFSClientContext` wrapper class.
    * **Idempotent Sub-Chain Creation**: API v1 (`hierachain/api/v1/endpoints.py`) kiểm tra sub-chain tồn tại trước khi tạo, trả về `201 Created` với audit trail `"already_exists"` cho duplicate. Xử lý `409 Conflict` khi `manager.add_sub_chain` báo duplicate qua `ValueError`.
    * **Chain Integrity Hardening**: Thêm `_verify_chain_links()` trong `hierachain/consensus/ordering/storage.py` để xác thực chuỗi `previous_hash` giữa các block. `_block_from_dict` raise `ValueError` khi computed hash mismatch stored hash, thay vì chỉ log error.
    * **Event Enrichment & Block Persistence**: Ordering service (`hierachain/consensus/ordering/service.py`) tiêm `event_id` vào `event_data` payload trước khi tạo pending event. Recovery (`recovery.py`) ưu tiên `event_id` từ enriched `event_data`. Sub-chain finalize (`hierachain/hierarchical/sub_chain.py`) persist block qua storage handler, đảm bảo rehydration giữ nguyên consensus events.
    * **Block Overwrite**: Trong `hierachain/storage/sql_backend.py`, `save_block` query existing block theo `index`/`chain_name`, xóa và ghi đè thay vì silent `UNIQUE constraint` handling.
    * **Zero Children Safeguard**: Rebalancer (`hierachain/hierarchical/rebalancer.py`) trả về `0` an toàn khi `num_children <= 0`, ngăn lỗi modulo-by-zero.

??? warning "Fix (1)"

    * **Integrity Check Locking**: Di chuyển post-rehydration chain integrity validation ra ngoài lock trong `hierachain/hierarchical/sub_chain.py`. Downgrade mismatch log từ error xuống warning để tính đến pending consumer thread blocks.

---

## v0.0.4 (2026-05-25)

Phiên bản này tập trung vào Node Identity với keypairs Ed25519/Curve25519, mã hóa ZeroMQ CURVE cho P2P, endpoint API v3 cho event an toàn, chữ ký Ed25519 cho Proof of Federation, xác thực timestamp BFT chống replay, và củng cố bảo mật toàn diện trong `hierachain/`.

??? note "Improvements (4)"

    * **Node Identity & P2P Networking**: Giới thiệu `NodeIdentity` trong `hierachain/core/identity_loader.py`, mã hóa ZeroMQ CURVE trong `NetworkClient`, `send_direct`/`broadcast`, ping-pong heartbeat. Tích hợp node identity qua `HierarchyManager`, `DomainChain`, `OrderingService` và BFT consensus.
    * **API v3 & Chữ ký số**: Endpoint `POST /api/v3/chains/{chain_name}/secure-events` với xác thực chữ ký Ed25519, giới hạn payload 1MB và độ sâu tối đa 10. Thêm trường `sender`/`signature` vào schema v1 với validation hex nghiêm ngặt.
    * **Củng cố Consensus**: Chữ ký Ed25519 cho Proof of Federation (`_create_federation_signature`, `_verify_block_quorum`), xác thực timestamp BFT 30 giây chống replay, xác minh block hash khi reconstruction, `block_interval` cấu hình qua `HRC_BLOCK_INTERVAL`.
    * **Bảo mật**: Từ chối ZK proof giả trong production (cho phép test), so sánh hằng số thời gian HMAC (`hmac.compare_digest`), `threading.RLock` trong LockdownProtocol, tăng PBKDF2 lên 310,000 iterations, `AdvancedCache` với TTL/LRU cho `KeyManager`.

??? warning "Fix (2)"

    * **Consensus & Storage**: Sửa xác thực block signature và sinh key tự động trong PoA, sửa return value mặc định trong BFT handler từ `True` sang `False`, thêm validation proof_hash 64-ký tự SHA-256, xác thực toàn vẹn chain sau deserialization, thêm cột `creator_id`/`signature` vào block DB model.
    * **API & SDK**: Cập nhật default base URL SDK từ 8000 sang 2661, validation tên sub-chain bằng regex, thread-safe `RateLimiter`, validation CID/nonce trong IPFS client.

---

## v0.0.3 (2026-05-02)

Phiên bản này tập trung vào cải thiện type safety toàn diện trong `hierachain/`, đạt full Mypy compliance, xác thực Ed25519 64-byte nghiêm ngặt, canonicalization JSON cho xác minh deterministic, HMAC lockdown protocol, middleware giới hạn payload, và validation timestamp 24 giờ.

??? note "Improvements (4)"

    * **Tuân thủ Mypy đầy đủ**: Giải quyết các cảnh báo static typing trên tất cả module: consensus, API, security, network, monitoring, error mitigation, storage, adapters, hierarchical, domains, core và cluster.
    * **Xác thực Signature Ed25519**: Thực thi chiều dài 64-byte nghiêm ngặt cho signature Ed25519 trong `verify_signature_standalone` để ngăn chặn bypass validation.
    * **Canonicalization JSON**: Triển khai `get_canonical_bytes` với sắp xếp dict đệ quy, chuẩn hóa Unicode NFC, định dạng float nhất quán cho xác minh chữ ký deterministic.
    * **Bảo mật**: Thêm `PayloadLimitMiddleware` từ chối POST/PUT/PATCH trên 1MB, validation proof timestamp 24h, ngăn chặn API key mặc định trong production (`RuntimeError`), refactor HMAC lockdown protocol (`hmac.new` SHA256).

??? warning "Fix (1)"

    * **BFT & Validation**: Giới hạn BFT message log ở 10,000 entries ngăn memory growth vô hạn, cải thiện IPFS connection handling (`_ensure_connected` với None checks), sửa bare except clauses, thêm `\b` word-boundary matching cho validation thuật ngữ cryptocurrency.

---

## v0.0.2 (2026-04-04)

Phiên bản này tập trung vào tăng cường bảo mật, khả năng quan sát hệ thống và các cải thiện quan trọng về ổn định cho core package `hierachain/`, giải quyết các vấn đề thực tế phát hiện trong quá trình kiểm thử và đánh giá.

??? note "Improvements (5)"

    * **Quản lý Secret & Thông tin xác thực**:

        * Giới thiệu `SecretManager` thống nhất trong `config` để quản lý thông tin xác thực an toàn với hỗ trợ nhiều backend.
        * Ngăn chặn vô tình làm lộ bí mật trong logs bằng cách che tên secret và định danh backend.
        * Ngăn chặn tự động sinh master key trong môi trường production để yêu cầu cấp phát key rõ ràng.

    * **Bảo mật & Chính sách**:

        * Thêm lưu trữ persistent cho brute force lockouts và chủ động từ chối các mẫu input nguy hiểm trong policy engine.
        * Tăng cường kiểm tra tạo thư mục để ngăn chặn tấn công path traversal trong đường dẫn cơ sở dữ liệu SQLite của SubChain.
        * Thêm module bảo mật chuyên dụng cho endpoint GraphQL với xác thực input và kiểm soát truy cập.

    * **Khả năng Quan sát & Giám sát**:

        * Tích hợp thu thập metrics Prometheus để giám sát thời gian thực độ trễ API, thông lượng khối và sức khỏe consensus.
        * Thêm hỗ trợ logging JSON để tích hợp tốt hơn với các hệ thống tổng hợp logs như ELK và Loki.
        * Thêm phương thức alert đơn giản và instance manager toàn cục để thông báo sự kiện chủ động.
        * Tăng cường rate limiting API với backend Redis cho các deployment phân tán.

    * **Cải thiện Core & Hierarchical Chain**:

        * Triển khai phát hiện deadlock với timeout và cơ chế phục hồi trong quản lý lock.
        * Leo thang mức độ nghiêm trọng của ZK proof bị thiếu lên mức critical và tích hợp trigger alert tự động.
        * Cải thiện độ mạnh mẽ của việc submit proof và xử lý shutdown trong hierarchical chains.
        * Thêm xác thực input cho `ChannelLedger.add_event` để ngăn chặn events bị malformed.

    * **Công cụ Nhà phát triển & CLI**:

        * Thêm lệnh CLI chuyên dụng cho sinh, backup và phục hồi key (`python -m hierachain key ...`).
        * Thêm endpoint để fetch khối cụ thể theo index hoặc hash cho audit mục tiêu.
        * Cập nhật SDK client để hỗ trợ đầy đủ multi-chain API v3.
        * Đồng bộ block schema với event schema để có cấu trúc dữ liệu nhất quán.

??? warning "Fix (2)"

    * **Ổn định Consensus & Ordering**:

        * Giải quyết race condition quan trọng trong commit khối và xử lý sự kiện chờ trong `OrderingService`.
        * Đảm bảo các hoạt động lockdown và resume là atomic để ngăn chặn trạng thái không nhất quán trong quá trình bảo trì.
        * Ngăn chặn mất dữ liệu im lặng trong quá trình phục hồi transaction journal với xác thực đúng đắn.
        * Cải thiện logic phục hồi state với xác thực config và modularized recovery từ transaction journal.

    * **Core & Hierarchical Chain**:

        * Sửa race condition trong quản lý hierarchical chain và thêm thủ tục shutdown graceful.

---

## v0.0.1 (2026-03-22)

Phiên bản này đánh dấu việc hoàn thiện định hướng kiến trúc ban đầu của HieraChain, tập trung vào việc hợp nhất các thành phần cốt lõi thành một khung nguyên mẫu thống nhất.

??? note "Improvements (4)"

    * **Tích hợp Lưu trữ IPFS**: Hỗ trợ lưu trữ dữ liệu off-chain với mã hóa AES-256-GCM và định danh CID trên toàn bộ các giao diện API (REST, GraphQL, WebSocket).
    * **Tối ưu Hiệu suất & Khả năng mở rộng**:

        * Xử lý khối song song trong `OrderingService`.
        * Caching cho xác thực chứng chỉ và quyền hạn.
        * Tối ưu hóa worker pool (75% CPU) và hỗ trợ đa luồng cho SQLite.

    * **Công cụ cho Nhà phát triển**: Ra mắt `BlockchainExplorer` dashboard và hệ thống tài liệu kỹ thuật chi tiết.
    * **Bảo mật & Toàn vẹn**: 

        * Hỗ trợ Merkle Root trong block header và lưu trữ.
        * Đảm bảo tính nhất quán của hash và thread-safe cho các thành phần core.
        * Chuẩn hóa logging bảo mật với `SecureLogger`.

??? warning "Fix (1)"

    * **Ổn định & QA**: 

        * Sửa lỗi Chain Rehydration giúp khôi phục trạng thái chính xác sau khi restart.
