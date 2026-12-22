"""
Node management commands.
"""

import os

import click

from hierachain.config.serialization import dumps_json
from hierachain.config.settings import settings


@click.group(name="node")
def node_group() -> None:
    """Node management commands."""


@node_group.command(name="start")
@click.option('--host', default=None, help='Bind socket to this host.')
@click.option('--port', default=None, type=int, help='Bind socket to this port.')
@click.option('--reload', is_flag=True, help='Enable auto-reload.')
def start_node(host: str | None, port: int | None, reload: bool) -> None:
    """Start the HieraChain API node."""
    settings_class = type(settings)
    if host is not None:
        settings.API_HOST = host
        setattr(settings_class, "API_HOST", host)
        os.environ["HRC_API_HOST"] = host
    if port is not None:
        settings.API_PORT = port
        setattr(settings_class, "API_PORT", port)
        os.environ["HRC_API_PORT"] = str(port)
    if reload:
        settings.LOG_LEVEL = "DEBUG"
        setattr(settings_class, "LOG_LEVEL", "DEBUG")
        os.environ["HRC_LOG_LEVEL"] = "DEBUG"
    from hierachain.api.server import run_server

    run_server()


@node_group.command(name="init")
@click.option('--data-dir', default="./data", help='Directory for node configuration and hierarchy storage.')
def init_node(data_dir: str) -> None:
    """Initialize node configuration and directories."""
    absolute_data_dir = os.path.abspath(data_dir)
    click.echo(f"Initializing node at {absolute_data_dir}...")
    try:
        os.makedirs(absolute_data_dir, exist_ok=True)
    except OSError as exc:
        raise click.ClickException(f"Could not create data directory: {exc}") from exc

    absolute_config_path = os.path.join(absolute_data_dir, "config.yaml")
    database_path = os.path.join(absolute_data_dir, "hierachain.db")
    config = {
        "database_url": f"sqlite:///{database_path}",
        "node_id": "node_1",
    }
    try:
        with open(absolute_config_path, "x", encoding="utf-8") as config_file:
            config_file.write("# HieraChain Configuration\n")
            database_url = dumps_json(config["database_url"])
            node_id = dumps_json(config["node_id"])
            config_file.write(f"database_url: {database_url}\n")
            config_file.write(f"node_id: {node_id}\n")
    except FileExistsError:
        click.echo(f"Configuration already exists: {absolute_config_path}")
    except OSError as exc:
        raise click.ClickException(f"Could not write node configuration: {exc}") from exc

    click.echo("Initialization complete.")


@node_group.command(name="backup")
@click.option('--data-dir', default="data", help='Node data directory to back up (server must be stopped).')
@click.option('--out', required=True, help='Empty backup destination directory.')
def backup_node(data_dir: str, out: str) -> None:
    """Back up a stopped node's durable data with a SHA-256 manifest."""
    from hierachain.cli.backup import create_backup

    try:
        manifest = create_backup(data_dir, out)
    except (OSError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    files = manifest.get("files")
    count = len(files) if isinstance(files, list) else 0
    click.echo(f"Backup complete: {count} file(s) written to {out}")
    click.echo("The backup includes secret material (.env/keys); store it accordingly.")


@node_group.command(name="restore")
@click.option('--backup', required=True, help='Backup directory created by node backup.')
@click.option('--data-dir', default="data", help='Empty target data directory.')
@click.option('--verify/--no-verify', default=True, help='Verify manifest checksums before and after restore.')
def restore_node(backup: str, data_dir: str, verify: bool) -> None:
    """Verify and restore a node backup into an empty data directory."""
    from hierachain.cli.backup import restore_backup

    try:
        manifest = restore_backup(backup, data_dir, verify=verify)
    except (OSError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    files = manifest.get("files")
    count = len(files) if isinstance(files, list) else 0
    click.echo(f"Restore complete: {count} file(s) written to {data_dir}")
