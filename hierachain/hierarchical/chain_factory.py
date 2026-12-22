"""Chain construction factories injected into the hierarchy manager."""

import importlib
from collections.abc import Mapping

from hierachain.core.identity_loader import NodeIdentity
from hierachain.hierarchical.sub_chain import SubChain


def make_domain_chain(
    name: str,
    domain_type: str = "generic",
    *,
    metadata: Mapping[str, object] | None = None,
    config: Mapping[str, object] | None = None,
    node_identity: NodeIdentity | None = None,
) -> SubChain:
    module = importlib.import_module("hierachain.domains.chains.domain_chain")
    domain_chain = getattr(module, "DomainChain")
    return domain_chain(
        name, domain_type, metadata=metadata, config=config, node_identity=node_identity
    )


def make_sub_chain(
    name: str,
    domain_type: str = "generic",
    *,
    config: Mapping[str, object] | None = None,
    node_identity: NodeIdentity | None = None,
) -> SubChain:
    return SubChain(name, domain_type, config=config, node_identity=node_identity)
