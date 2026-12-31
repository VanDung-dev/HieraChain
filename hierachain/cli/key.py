"""
Key management commands.
"""

import os
from pathlib import Path

import click
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hierachain.config.serialization import dumps_json, loads_json
from hierachain.security.key_file import API_KEY_SCOPES, add_key_to_file, load_key_file, open_revocation_store
from hierachain.security.key_manager import KeyManager


@click.group()
def key_group() -> None:
    """Key management commands."""


@key_group.command()
@click.option(
    '--output', '-o',
    default='validator_key.json',
    help='Output file path for the generated key pair (default: validator_key.json)'
)
@click.option(
    '--format',
    'key_format',
    type=click.Choice(['json', 'hex']),
    default='json',
    help='Output format (default: json)'
)
@click.option('--node-id', help='Write a complete node identity file for this node instead of a bare key pair')
@click.option('--msp-id', default='default', show_default=True, help='Membership provider ID of the node identity')
def generate(output: str, key_format: str, node_id: str | None, msp_id: str) -> None:
    """Generate a new Ed25519 key pair for validators."""
    if node_id is not None and (key_format != 'json' or not node_id.strip() or not msp_id.strip()):
        raise click.ClickException("A node identity needs the json format and non-blank IDs")
    key = Ed25519PrivateKey.generate()
    private_key = key.private_bytes_raw().hex()
    public_key = key.public_key().public_bytes_raw().hex()

    data = (
        {"private_key": private_key, "public_key": public_key} if node_id is None
        else {"node_id": node_id, "msp_id": msp_id, "signing_key": private_key, "signing_public_key": public_key}
    )
    payload = (
        dumps_json(data, indent=2).encode("utf-8")
        if key_format == 'json'
        else f"{private_key}\n{public_key}\n".encode('ascii')
    )
    try:
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as file:
            file.write(payload)
    except OSError as exc:
        raise click.ClickException(f"Could not create key file {output}: {exc.strerror}") from exc

    click.echo(f"Key pair generated and saved to: {output}")
    click.echo(f"Public Key: {public_key}")
    if node_id is not None:
        click.echo(f"Entry for HRC_BLOCK_TRUSTED_KEYS_FILE: {dumps_json({node_id: public_key})}")


def _read_key_file(input_file: str) -> dict[str, str]:
    """Read a JSON key file or a two-line hex key file."""
    try:
        with open(input_file, 'rb') as file:
            payload = file.read()
        if payload.lstrip().startswith(b'{'):
            data: object = loads_json(payload)
            if not isinstance(data, dict):
                raise ValueError("Expected a key object")
        else:
            private_key, public_key = payload.decode('ascii').splitlines()
            data = {"private_key": private_key, "public_key": public_key}
        private_key = data.get("private_key", data.get("signing_key"))
        public_key = data.get("public_key", data.get("signing_public_key"))
        if not isinstance(private_key, str) or not isinstance(public_key, str):
            raise ValueError("Expected private_key and public_key strings")
        return {"private_key": private_key, "public_key": public_key}
    except (OSError, UnicodeError, ValueError) as exc:
        raise click.ClickException(f"Could not read key file {input_file}: {exc}") from exc


@key_group.command()
@click.option(
    '--input', '-i',
    'input_file',
    default='validator_key.json',
    help='Input file path containing the key pair (default: validator_key.json)'
)
def show(input_file: str) -> None:
    """Show key pair information from a key file."""
    data = _read_key_file(input_file)

    public_key = data.get("public_key", "N/A")
    click.echo(f"Key file: {input_file}")
    click.echo(f"Public Key:  {public_key}")
    click.echo("Private Key: (masked)")


@key_group.command()
@click.option(
    '--input', '-i',
    'input_file',
    default='validator_key.json',
    help='Input file path containing the key pair (default: validator_key.json)'
)
def verify(input_file: str) -> None:
    """Verify a key pair is valid."""
    data = _read_key_file(input_file)

    try:
        private_key_hex = data["private_key"]
        private_key_bytes = bytes.fromhex(private_key_hex)
        key = Ed25519PrivateKey.from_private_bytes(private_key_bytes)
        public_key = key.public_key().public_bytes_raw().hex()

        if public_key == data.get("public_key"):
            click.echo("Key pair is valid.")
        else:
            click.echo("Key pair is INVALID: Public key mismatch.", err=True)
            raise click.Abort()
    except (KeyError, ValueError) as e:
        click.echo(f"Invalid key file format: {e}", err=True)
        raise click.Abort()


_keys_file_option = click.option(
    '--file', '-f',
    'keys_file',
    envvar='HRC_API_KEYS_FILE',
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help='API key file of the server (default: HRC_API_KEYS_FILE)'
)


@key_group.command('create-api-key')
@click.option('--user-id', required=True, help='User that the key authenticates')
@click.option(
    '--permission', '-p',
    'permissions',
    multiple=True,
    required=True,
    type=click.Choice(API_KEY_SCOPES),
    help='Permission scope; repeat for several'
)
@click.option('--expires-in-days', type=click.IntRange(min=1), help='Days until the key expires (default: never)')
@_keys_file_option
def create_api_key(
    user_id: str, permissions: tuple[str, ...], expires_in_days: int | None, keys_file: Path,
) -> None:
    """Create an API key and add it to the server's key file."""
    if not user_id.strip():
        raise click.ClickException("--user-id must not be blank")
    expires_in = expires_in_days * 86400 if expires_in_days is not None else None
    try:
        api_key = add_key_to_file(keys_file, user_id, list(dict.fromkeys(permissions)), expires_in)
    except (OSError, RuntimeError) as exc:
        raise click.ClickException(f"Could not update {keys_file}: {exc}") from exc
    click.echo(f"API key for {user_id} added to {keys_file}. A running server loads it on the next request.", err=True)
    click.echo(api_key)


@key_group.command('revoke-api-key')
@click.option('--user-id', help='Revoke every key of this user; without it, one key is asked for')
@_keys_file_option
def revoke_api_key(user_id: str | None, keys_file: Path) -> None:
    """Revoke API keys; running servers that share the revocation store reject them at once."""
    try:
        records = load_key_file(keys_file)
        revoked: list[str]
        if user_id is not None:
            revoked = [api_key for api_key, record in records.items() if record["user_id"] == user_id]
        else:
            entered: str = click.prompt("API key", hide_input=True)
            revoked = [entered] if entered in records else []
        if not revoked:
            raise click.ClickException("No matching API key in the key file")
        manager = KeyManager(storage_backend=records, revocation_store=open_revocation_store())
        for api_key in revoked:
            manager.revoke_key(api_key)
    except (OSError, RuntimeError) as exc:
        raise click.ClickException(f"Could not revoke: {exc}") from exc
    click.echo(f"Revoked {len(revoked)} API key(s)")
