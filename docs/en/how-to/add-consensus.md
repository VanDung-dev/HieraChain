---
title: "Add/Customize Consensus"
description: "Configure PoA or add a block consensus implementation through BaseConsensus."
icon: material/cog-sync
---

# Add/Customize Consensus

Use this guide to configure PoA or integrate a block consensus implementation through `BaseConsensus`. The [PoF sharing workflow](../consensus/pof.md) runs over PoA.

## Configure PoA

1. Set MainChain consensus to PoA. The MainChain selector takes precedence over `HRC_CONSENSUS_TYPE`.

    ```dotenv
    # .env (example)
    HRC_MAINCHAIN_CONSENSUS=proof_of_authority
    HRC_ZK_REQUIRED_MAINCHAIN=false
    ```

Sub-Chains default to PoA. PoF can also be selected as a chain's own consensus type with `config={"consensus_type": "proof_of_federation"}`, including in production when its startup readiness requirements are met. See [PoF Linking Layer over PoA](../consensus/pof-linking.md).

2. Start API server and verify basic flow works:

    ```bash
    python -m hierachain
    ```

3. Provision the signing identity, trusted keys and any API key as described in [Quickstart](../getting-started/quickstart.md). The example below assumes authentication is disabled in dev/test. Submit an event, then read blocks to confirm commitment before submitting its proof:

    ```bash
    curl -s -X POST http://localhost:2661/api/ledger/chains/supply_chain/create
    curl -s -X POST http://localhost:2661/api/ledger/chains/supply_chain/events \
      -H 'Content-Type: application/json' \
      -d '{"entity_id":"PROD-001","event_type":"production_complete","details":{"quantity":100}}'
    curl -s http://localhost:2661/api/ledger/chains/supply_chain/blocks
    ```

After the event appears in a persisted block, submit the proof:

```bash
curl -s -X POST http://localhost:2661/api/ledger/chains/supply_chain/submit-proof
```

## Add a consensus implementation

1. Review the standard interface and existing implementations:

    * Base: `hierachain/consensus/base_consensus.py`
    * PoA: `hierachain/consensus/proof_of_authority.py`
    * PoF linking layer: `hierachain/consensus/proof_of_federation.py`

2. Create new class extending `BaseConsensus` (example):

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

3. Wiring at initialization point (factory/integration point):

    * Update chain initialization and `validate_ledger_runtime()` to register the new selector and define its supported environments.
    * If a factory exists, add the mapping case `my_consensus` → `MyConsensus`.

4. Test the implemented `can_create_block()`, `finalize_block()` and `validate_block()` methods, including invalid signatures and unauthorized proposers. Then verify the API integration: submit an event, wait for its persisted Sub-Chain block, and submit its proof. The base interface has no `propose` or `commit` methods.

The abstract-method stubs above are intentionally incomplete and cannot finalize valid blocks. Merely defining the class does not install it into MainChain, SubChain or the API.

## Related

* Architecture/Consensus: [Consensus & Ordering](../architecture/consensus.md)
* Hierarchical Module: [Hierarchical](../modules/hierarchical.md)
* Config Reference: [Config](../reference/config.md)
* API Ledger: [API Ledger](../reference/api-ledger.md)
