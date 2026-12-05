import time

from hierachain.consensus.ordering.types import REJECTED_EVENT, PendingEvent
from hierachain.error_mitigation.journal import EventJournal

class OrderingRejections:
    def __init__(self, journal: EventJournal) -> None:
        self.journal: EventJournal = journal
        self._channels_by_event: dict[str, str] = {}

    def restore(self) -> None:
        channels_by_event: dict[str, str] = {}
        for record in self.journal.replay():
            event_id = record.get("entity_id")
            channel_id = record.get("channel_id")
            if (
                record.get("event") != REJECTED_EVENT
                or not isinstance(event_id, str) or not event_id
                or not isinstance(channel_id, str)
                or channels_by_event.get(event_id, channel_id) != channel_id
            ):
                raise ValueError("Invalid ordering rejection journal record")
            channels_by_event[event_id] = channel_id
        self._channels_by_event = channels_by_event

    def contains(self, event_id: str, channel_id: str | None = None) -> bool:
        stored_channel = self._channels_by_event.get(event_id)
        if stored_channel is None:
            return False
        if channel_id is not None and stored_channel != channel_id:
            raise ValueError(f"Event ID {event_id} is already bound to a different channel")
        return True

    def record(self, event: PendingEvent) -> None:
        if self.contains(event.event_id, event.channel_id):
            return
        result = self.journal.log_event({
            "entity_id": event.event_id,
            "event": REJECTED_EVENT,
            "timestamp": time.time(),
            "channel_id": event.channel_id,
        })
        if result is not True:
            raise RuntimeError(f"Could not persist rejection for event {event.event_id}")
        self._channels_by_event[event.event_id] = event.channel_id

    def close(self) -> None:
        self.journal.close()
