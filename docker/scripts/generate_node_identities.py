"""
Generate cryptographic node identities for HieraChain test deployments.
Includes Ed25519 signing keys, Curve25519 ZMQ transport keys,
and X25519 WireGuard keys for multi-region P2P mesh simulation.
"""

import argparse
import base64
import json
import os
import secrets
from pathlib import Path
from typing import Dict, List, TypedDict, cast

from nacl.public import PrivateKey
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

NODE_WG_IPS: Dict[str, str] = {
    "node1": "10.200.1.1",
    "node2": "10.200.2.1",
    "node3": "10.200.3.1",
    "node4": "10.200.4.1",
}
NODE_WG_ENDPOINTS: Dict[str, str] = {
    "node1": "172.29.0.10",
    "node2": "172.29.0.11",
    "node3": "172.29.0.12",
    "node4": "172.29.0.13",
}
NODE_P2P_PORTS: Dict[str, int] = {
    "node1": 5001,
    "node2": 5002,
    "node3": 5003,
    "node4": 5004,
}

HOSPITAL_PLATFORM_SCOPES = (
    "chains", "chains:manage", "events", "proofs", "organizations:manage", "channels:manage", "federation:manage",
)
HOSPITAL_PARTNER_SCOPES = ("chains", "federation:access")
HOSPITAL_PARTNER_USERS = tuple(f"hospital-{letter}-access" for letter in "bcd")


class GeneratedNodeIdentity(TypedDict):
    node_id: str
    msp_id: str
    signing_key: str
    signing_public_key: str
    transport_secret_key: str
    transport_public_key: str
    wireguard_private_key: str
    wireguard_public_key: str
    wireguard_ip: str


class WireGuardPeer(TypedDict):
    node_id: str
    wireguard_public_key: str
    wg_ip: str
    endpoint: str


def generate_wireguard_keypair() -> tuple[str, str]:
    private_key = X25519PrivateKey.generate()
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(private_bytes).decode(), base64.b64encode(public_bytes).decode()


def generate_node_identity(node_id: str, msp_id: str) -> GeneratedNodeIdentity:
    signing_key = ed25519.Ed25519PrivateKey.generate()
    signing_public_key = signing_key.public_key()

    signing_secret_hex = signing_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    ).hex()

    signing_public_hex = signing_public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()

    _transport_keypair = PrivateKey.generate()
    transport_public = _transport_keypair.public_key.encode().hex()
    transport_secret = _transport_keypair.encode().hex()

    wg_private, wg_public = generate_wireguard_keypair()

    return {
        "node_id": node_id,
        "msp_id": msp_id,
        "signing_key": signing_secret_hex,
        "signing_public_key": signing_public_hex,
        "transport_secret_key": transport_secret,
        "transport_public_key": transport_public,
        "wireguard_private_key": wg_private,
        "wireguard_public_key": wg_public,
        "wireguard_ip": NODE_WG_IPS.get(node_id, ""),
    }


def _write_identity(node_dir: str, identity: GeneratedNodeIdentity) -> None:
    os.makedirs(node_dir, exist_ok=True)
    identity_path = os.path.join(node_dir, "identity.json")
    with os.fdopen(os.open(identity_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(identity, f, indent=4)
    os.chmod(identity_path, 0o600)
    print(f"Generated identity for {identity['node_id']} at {identity_path}")
    print(f"  Public Key: {identity['signing_public_key'][:16]}...")


def _write_peers_env(node_dir: str, peers: List[str]) -> None:
    peers_env_path = os.path.join(node_dir, "peers.env")
    with open(peers_env_path, "w") as f:
        peers_list_str = ",".join(peers).replace("$", "$$")
        f.write(f"HRC_PEERS={peers_list_str}\n")
    print(f"Generated peers.env for {os.path.basename(node_dir)}")


def _write_wg_config(
    node_dir: str, node_id: str, identity: GeneratedNodeIdentity, wg_peers: list[WireGuardPeer]
) -> None:
    wg_conf_path = os.path.join(node_dir, "wg0.conf")
    lines = [
        "[Interface]",
        f"PrivateKey = {identity['wireguard_private_key']}",
        "ListenPort = 51820",
        "",
    ]
    for peer in wg_peers:
        lines.extend([
            "[Peer]",
            f"# {peer['node_id']}",
            f"PublicKey = {peer['wireguard_public_key']}",
            f"Endpoint = {peer['endpoint']}:51820",
            f"AllowedIPs = {peer['wg_ip']}/32",
            "PersistentKeepalive = 25",
            "",
        ])
    with open(wg_conf_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"Generated wg0.conf for {node_id}")


def main(base_dir: str = "docker/nodes") -> None:
    nodes: List[str] = ["node1", "node2", "node3", "node4"]
    os.makedirs(base_dir, exist_ok=True)

    all_identities: dict[str, GeneratedNodeIdentity] = {}

    print("=== Generating HieraChain Node Identities ===")

    for i, node_id in enumerate(nodes, 1):
        node_dir: str = os.path.join(base_dir, node_id)
        msp_id = f"Org{i}-MSP"
        identity = generate_node_identity(node_id, msp_id)
        _write_identity(node_dir, identity)
        all_identities[node_id] = identity

    # Build WireGuard peer info for wg0.conf generation
    wg_peer_info: dict[str, WireGuardPeer] = {}
    for node_id in nodes:
        wg_peer_info[node_id] = {
            "node_id": node_id,
            "wireguard_public_key": all_identities[node_id]["wireguard_public_key"],
            "wg_ip": NODE_WG_IPS[node_id],
            "endpoint": NODE_WG_ENDPOINTS[node_id],
        }

    print("\n=== Generating WireGuard Configs ===")

    for node_id in nodes:
        node_dir = os.path.join(base_dir, node_id)
        peers = [p for pid, p in wg_peer_info.items() if pid != node_id]
        _write_wg_config(node_dir, node_id, all_identities[node_id], peers)

    print("\n=== Generating Peers.env (WireGuard IPs) ===")

    for node_id in nodes:
        other_peers: List[str] = []
        for peer_id in nodes:
            if peer_id == node_id:
                continue
            peer_info = all_identities[peer_id]
            peer_str = f"{peer_id}@{NODE_WG_IPS[peer_id]}:{NODE_P2P_PORTS[peer_id]}:{peer_info['transport_public_key']}"
            other_peers.append(peer_str)
        _write_peers_env(os.path.join(base_dir, node_id), other_peers)

    trusted_block_keys = {
        node_id: identity["signing_public_key"]
        for node_id, identity in all_identities.items()
    }
    for node_id in nodes:
        trust_path = os.path.join(base_dir, node_id, "trusted_block_keys.json")
        with open(trust_path, "w") as trust_file:
            json.dump(trusted_block_keys, trust_file, indent=4)

    peer_list_path = os.path.join(base_dir, "peers.json")
    with open(peer_list_path, "w") as f:
        json.dump({
            node_id: {
                "signing_public_key": identity["signing_public_key"],
                "transport_public_key": identity["transport_public_key"],
            }
            for node_id, identity in all_identities.items()
        }, f, indent=4)
    print(f"\nSaved all peer identities to {peer_list_path}")
    print("=== Identity generation complete ===")


def write_hospital_api_keys(path: Path) -> None:
    users = {"stress-platform": HOSPITAL_PLATFORM_SCOPES, **dict.fromkeys(HOSPITAL_PARTNER_USERS, HOSPITAL_PARTNER_SCOPES)}
    keys = {secrets.token_urlsafe(32): {"user_id": name, "permissions": permissions}
            for name, permissions in users.items()}
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
        json.dump(keys, output, indent=2)


def validate_hospital_api_keys(path: Path, platform_key: str = "") -> dict[str, str]:
    try:
        payload: object = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise RuntimeError("Cannot read a valid hospital test API-key JSON file") from exc
    if not isinstance(payload, dict) or any(not isinstance(record, dict) for record in payload.values()):
        raise RuntimeError("Hospital test API keys must be a JSON mapping of keys to user records")
    records = cast(dict[str, dict[str, object]], payload)

    problems = []
    partner_keys = {}
    for user in HOSPITAL_PARTNER_USERS:
        matches = [(key, record) for key, record in records.items() if record.get("user_id") == user]
        if len(matches) != 1 or not matches[0][0].strip():
            problems.append(f"expected one key for {user}")
            continue
        key, record = matches[0]
        permissions = record.get("permissions")
        if (not isinstance(permissions, list) or len(permissions) != len(HOSPITAL_PARTNER_SCOPES)
                or any(scope not in permissions for scope in HOSPITAL_PARTNER_SCOPES)):
            problems.append(f"{user} needs only the chains and federation:access scopes")
        else:
            partner_keys[user] = key

    platform: list[dict[str, object]]
    if platform_key:
        platform = [records[platform_key]] if platform_key in records else []
    else:
        platform = [
            record for key, record in records.items() if key.strip() and record.get("user_id") == "stress-platform"
        ]
    scopes = platform[0].get("permissions") if len(platform) == 1 else None
    if (not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes)
            or not ("all" in scopes or set(HOSPITAL_PLATFORM_SCOPES).issubset(scopes))):
        problems.append("the platform key needs chains, events, proofs and organization, channel and federation management")
    if platform_key in partner_keys.values():
        problems.append("the platform and recipient keys must be distinct")
    if problems:
        raise RuntimeError("; ".join(problems) + ". Generate a new test fixture with --hospital-api-keys.")
    return partner_keys


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="docker/nodes")
    key_action = parser.add_mutually_exclusive_group()
    key_action.add_argument("--hospital-api-keys", type=Path)
    key_action.add_argument("--check-hospital-api-keys", type=Path)
    args = parser.parse_args()
    if args.hospital_api_keys:
        write_hospital_api_keys(args.hospital_api_keys)
    elif args.check_hospital_api_keys:
        try:
            validate_hospital_api_keys(args.check_hospital_api_keys, os.getenv("HRC_API_KEY", "").strip())
        except RuntimeError as exc:
            parser.exit(1, f"ERROR: {exc}\n")
    else:
        main(args.output_dir)
