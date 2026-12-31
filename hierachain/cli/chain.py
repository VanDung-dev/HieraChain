"""
Chain management commands.
"""

import click

from hierachain.cli.store import get_all_chains, get_hierarchy_manager, get_sub_chain


@click.group()
def chain_group() -> None:
    """Chain management commands."""


@chain_group.command()
@click.argument(
    'chain_type',
    type=click.Choice(['supply_chain', 'healthcare', 'finance', 'manufacturing'])
)
@click.option('--name', required=True, help='Chain name')
@click.option('--parent', default='main', help='Parent chain')
@click.pass_context
def create(ctx: click.Context, chain_type: str, name: str, parent: str) -> None:
    """Create a durable sub-chain attached to the main chain."""
    if parent != "main":
        raise click.ClickException(
            "Nested parent chains are unsupported; --parent must be 'main'"
        )

    try:
        manager = get_hierarchy_manager(ctx)
        if manager.get_sub_chain(name) is not None:
            raise click.ClickException(f"Sub-chain already exists: {name}")
        if manager.create_sub_chain(name, chain_type) is not True:
            raise click.ClickException(f"Could not create sub-chain: {name}")
    except click.ClickException:
        raise
    except Exception as exc:
        raise click.ClickException(f"Could not create sub-chain {name}: {exc}") from exc

    click.echo(f"Successfully created {chain_type} sub-chain '{name}'")


@chain_group.command()
@click.argument('chain_name')
@click.pass_context
def submit_proof(ctx: click.Context, chain_name: str) -> None:
    """Anchor the latest block of a sub-chain on the MainChain."""
    if get_sub_chain(ctx, chain_name) is None:
        raise click.ClickException(f"Sub-chain not found: {chain_name}")
    try:
        manager = get_hierarchy_manager(ctx)
        submitted = manager.submit_proof_to_main_chain(chain_name)
        queued = not submitted and manager.get_main_chain().has_queued_proof(chain_name)
    except Exception as exc:
        raise click.ClickException(f"Could not submit proof: {exc}") from exc
    if queued:
        click.echo(f"Proof of {chain_name} is queued until the federation finalizes it")
        return
    if not submitted:
        raise click.ClickException(f"The proof of {chain_name} was not accepted; it needs a committed block")
    click.echo(f"Proof of {chain_name} is anchored on the MainChain")


@chain_group.command(name="list")
@click.pass_context
def list_chains(ctx: click.Context) -> None:
    """List all registered sub-chains from durable storage."""
    try:
        chains = get_all_chains(ctx)
        if not chains:
            click.echo("No sub-chains found")
            return
        
        click.echo("Available sub-chains:")
        for name, chain in chains.items():
            domain_type = getattr(chain, 'domain_type', 'generic')
            block_count = len(getattr(chain, 'chain', []))
            click.echo(f"  - {name} ({domain_type}) - {block_count} blocks")
        
    except click.ClickException:
        raise
    except Exception as exc:
        raise click.ClickException(f"Could not list sub-chains: {exc}") from exc
