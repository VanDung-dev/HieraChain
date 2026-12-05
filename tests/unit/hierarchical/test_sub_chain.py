"""
Unit tests for SubChain class and its consensus initialization behavior.
"""

from pathlib import Path

import pytest

from hierachain.config.settings import settings
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.hierarchical.sub_chain.base import SubChain


@pytest.fixture(autouse=True)
def isolated_ordering_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'ordering.db'}")


def test_sub_chain_default_consensus_is_poa() -> None:
    """Verify SubChain defaults to ProofOfAuthority regardless of global setting."""
    sub_chain = SubChain(name="pharmacy", domain_type="healthcare")
    assert isinstance(sub_chain.consensus, ProofOfAuthority)
    assert sub_chain.consensus.name == "pharmacy_PoA"
    sub_chain.stop()
