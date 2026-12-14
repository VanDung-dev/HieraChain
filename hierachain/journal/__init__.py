"""
Error mitigation module for HieraChain Ledger.

This module provides event journaling for durability.
"""

from hierachain.journal.journal import EventJournal, TransactionJournal

__all__ = [
    "EventJournal",
    "TransactionJournal",
]
