import importlib.util

import pytest

from hierachain import consensus, journal
from hierachain.config import Settings


def test_supported_consensus_imports_without_removed_engine() -> None:
    assert consensus.ProofOfAuthority("authority").name == "authority"
    assert consensus.ProofOfFederation("federation").name == "federation"
    assert not hasattr(journal, "ConsensusValidator")
    assert "ConsensusValidator" not in journal.__all__
    assert not any(name.startswith("BFT_") for name in dir(Settings))


@pytest.mark.parametrize("module", [
    "hierachain.consensus.bft",
    "hierachain.journal.consensus_validator",
])
def test_removed_consensus_modules_are_not_importable(module: str) -> None:
    assert importlib.util.find_spec(module) is None


@pytest.mark.parametrize("name", [
    "BFTConsensus",
    "BFTMessage",
    "ConsensusError",
    "MessageType",
    "create_bft_network",
    "sign_message",
    "validate_consensus_message",
    "verify_message_signature",
])
def test_removed_consensus_exports_are_unavailable(name: str) -> None:
    assert not hasattr(consensus, name)
    assert name not in consensus.__all__
