"""
SQL Adapter Base for HieraChain Ledger.

This module provides the abstract base class for all SQL database adapters.
Subclasses must implement:
- _get_connection(): context manager yielding a DB-API connection
- _init_schema(): create tables and indexes

Template method pattern:
- Public methods (store_chain, load_chain, etc.) are in the base class
- Each calls a corresponding _execute_* method with DB-specific SQL
- Default _execute_* implementations use SQLite-compatible dialect
- Override specific _execute_* methods for other DB dialects (MySQL, PostgreSQL, etc.)
"""

from abc import ABC
from typing import TypeVar

from hierachain.adapters.database.base.block_storage import SQLBlockStorage
from hierachain.adapters.database.base.chain_storage import SQLChainStorage
from hierachain.adapters.database.base.proof_storage import SQLProofStorage
from hierachain.adapters.database.base.query_storage import SQLEventQueryStorage
from hierachain.adapters.database.base.registry_storage import SQLRegistryStorage
from hierachain.adapters.database.channel_ledger_sql import ChannelLedgerSQLStorage

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")




class SQLBase(
    ChannelLedgerSQLStorage,
    SQLChainStorage,
    SQLBlockStorage,
    SQLProofStorage,
    SQLEventQueryStorage,
    SQLRegistryStorage,
    ABC,
):
    """
    Abstract base class for SQL database adapters.

    Default implementations use SQLite-compatible SQL dialect (?, :name placeholders).
    Subclasses override specific _execute_* methods for DB-specific SQL.
    """

    def __str__(self) -> str:
        return f"{self.__class__.__name__}()"
    def __repr__(self) -> str:
        return f"{self.__class__.__name__}()"
    def close(self) -> None:
        """Release any held resources. Default no-op for per-request connections."""
