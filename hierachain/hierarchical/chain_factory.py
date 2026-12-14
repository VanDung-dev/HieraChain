"""Chain construction factories injected into the hierarchy manager."""

from collections.abc import Mapping
from typing import TYPE_CHECKING

from hierachain.hierarchical.sub_chain import SubChain
from hierachain.security.identity_loader import NodeIdentity

if TYPE_CHECKING:
    from hierachain.domains.chains.domain_chain import DomainChain


def make_domain_chain(
    name: str,
    domain_type: str = "generic",
    *,
    metadata: Mapping[str, object] | None = None,
    config: Mapping[str, object] | None = None,
    node_identity: NodeIdentity | None = None,
) -> "DomainChain":
    from hierachain.domains.chains.domain_chain import DomainChain

    return DomainChain(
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
