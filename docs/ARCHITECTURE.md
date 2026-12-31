# HieraChain Architecture

The implementation under `hierachain/` is the source of truth. The maintained architecture pages are paired by language:

* [English architecture](en/architecture/overview.md) · [Kiến trúc tiếng Việt](vi/architecture/overview.md)
* [Consensus and ordering](en/architecture/consensus.md) · [Đồng thuận và ordering](vi/architecture/consensus.md)
* [Storage](en/modules/storage.md) · [Lưu trữ](vi/modules/storage.md)
* [Feature support](en/modules/hierarchical.md) · [Phạm vi tính năng](vi/modules/hierarchical.md)
* [Code map](en/reference/code-map.md) · [Bản đồ mã nguồn](vi/reference/code-map.md)
* [Authorization](en/security/authorization-access-control.md) · [Phân quyền](vi/security/authorization-access-control.md)

Sub-Chains order business events into trusted signed blocks; the MainChain stores proof anchors. Durable hierarchical storage uses SQLite, PostgreSQL or Redis with AOF. Sub-Chains use PoA; the MainChain uses PoA or PoF. Zero-knowledge proofs and contract execution are not implemented.

Event acceptance is distinct from block finality and durable proof visibility. WebSocket subscribers receive accepted events, not block commits. Off-chain IPFS payloads must be uploaded explicitly before an event refers to them. Nodes talk to each other over HTTP: federation members through `/internal/pof/*` and remote MainChain anchors through `/internal/mainchain/anchors`. TLS termination belongs to the deployment gateway.

Use the [developer guide](DEV_GUIDE.md) for local setup and the [codebase reference](CODEBASE_REFERENCE.md) for current source paths. These repository-level guides sit outside the English/Vietnamese Zensical source directories, so locale builds do not validate them.

See [the documentation build guide](README.md) for the English and Vietnamese Zensical configurations.

Dual licensed under [Apache-2.0](../LICENSE-APACHE) or [MIT](../LICENSE-MIT).
