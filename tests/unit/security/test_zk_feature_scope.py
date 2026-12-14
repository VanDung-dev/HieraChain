"""Production ZK placeholders must not return successful proofs or verification."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hierachain.config.settings import settings
from hierachain.security.verify.zk_verifier import ZKVerificationError, ZKVerifier
from hierachain.security.zk_prover import ZKProver


@pytest.mark.parametrize("environment", ["development", "test"])
def test_mock_verification_works_outside_pytest(environment: str) -> None:
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.update(HRC_ENV=environment, HRC_ENABLE_ZK_PROOFS="true", HRC_ZK_MODE="mock")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from hierachain.security import ZKProver, ZKVerifier\n"
            "assert 'pytest' not in sys.modules\n"
            "proof = ZKProver().generate_proof('a' * 64, 'b' * 64, 1)\n"
            "assert proof.success\n"
            "assert ZKVerifier().verify(proof.proof, proof.public_inputs)\n",
        ],
        cwd=Path(__file__).resolve().parents[3],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("enabled", [True, False])
def test_mock_verification_rejects_production(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setenv("HRC_ENV", "test")
    monkeypatch.setattr(settings, "ENABLE_ZK_PROOFS", enabled)
    proof = ZKProver(mode="mock").generate_proof("a" * 64, "b" * 64, 1)
    assert proof.success

    monkeypatch.setenv("HRC_ENV", "production")
    verifier = ZKVerifier(mode="mock")

    assert verifier.verify(proof.proof, proof.public_inputs) is False
    assert verifier.get_stats()["failed_verifications"] == 1


def test_production_proving_reports_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ZK_PROVING_KEY_PATH", "")
    monkeypatch.setattr(settings, "ZK_CIRCUIT_PATH", "")
    prover = ZKProver(mode="production")

    result = prover.generate_proof("a" * 64, "b" * 64, 1)

    assert result.success is False
    assert result.proof == b""
    assert result.error is not None
    assert "not yet implemented" in result.error
    assert prover.get_stats()["successful_generations"] == 0


def test_production_verification_reports_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ZK_VERIFICATION_KEY_PATH", "")
    verifier = ZKVerifier(mode="production")

    with pytest.raises(ZKVerificationError, match="not yet implemented"):
        verifier.verify(
            b"unsupported-proof",
            {"old_state_root": "a" * 64, "new_state_root": "b" * 64, "block_index": 1},
        )

    assert verifier.get_stats()["successful_verifications"] == 0
