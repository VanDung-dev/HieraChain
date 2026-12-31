---
title: "WebSocket Streaming"
description: "Real-time subscription and push protocol for accepted ledger events."
icon: material/connection
---

# WebSocket real-time streaming

## Overview

The WebSocket API accepts chain and channel subscriptions. A new Sub-Chain submission calls `broadcast_event()` and a new channel submission calls `broadcast_channel_event()`. Non-empty `event_types` subscriptions receive only messages whose identifiable event type matches; an empty subscription receives all events for the chain. Connections subscribed to `all` receive the events of every chain they may read, but no channel events. Duplicate submissions reuse the event ID without another notification. Each channel delivery checks the authenticated member's current read policy, including when a Sub-Chain has the same name. The server does not announce block commits; an application in the same process can send its own message with `broadcast_to_chain()`. An asyncio ping task removes connections when a send fails or times out.

`WebSocketManager` is a singleton (`ws_manager`) shared by the routes within one API process. Multiple workers have separate connection registries.

## Flow diagram: connection and broadcast lifecycle

```mermaid
sequenceDiagram
    autonumber
    participant Client as 🖥️ Browser / SDK Client
    participant WS as 🔌 WebSocket Endpoint
    participant WSM as 📡 WebSocketManager
    participant SC as Event submission route

    Client->>WS: WebSocket Upgrade (GET /ws?chain_name=supply_chain)
    WS->>WSM: connect(connection_id, websocket, chain_name)
    WSM->>WSM: Check max_connections (default 1000)
    WSM->>WSM: Registry.add(connection_id, conn)
    WSM->>WSM: SubscriptionManager.subscribe_to_chain(connection_id, chain_name)
    WS-->>Client: { "type": "connected", "connection_id": "..." }

    opt Client subscribes to specific event types
        Client->>WS: { "type": "subscribe", "chain_name": "supply_chain", "event_types": ["quality_check", ...] }
        WS->>WSM: subscribe(connection_id, chain_name, event_types)
        WSM->>WSM: SubscriptionManager.subscribe_to_event_type(...)
    end

    Note over SC: The ledger journaled a new event

    SC->>WSM: broadcast_event(chain_name, event_data)
    WSM->>WSM: Collect chain and 'all' subscribers
    loop Each subscriber
        WSM->>WSM: Check event type and current read access
        WSM->>Client: send_text(JSON { type: "event", chain_name: chain_name, data: event_data })
    end
```

## Flow diagram: ping and stale connection cleanup

```mermaid
sequenceDiagram
    autonumber
    participant BG as 🔄 PingLoopRunner (background)
    participant WSM as 📡 WebSocketManager
    participant Client as 🖥️ Client

    Note over BG: Every 30 seconds

    loop Each active connection
        BG->>Client: send_text JSON ping with 10s timeout
        alt Send succeeds
            Note over BG: Keep connection; no pong wait
        else Send failure or timeout
            BG->>WSM: disconnect(connection_id)
            WSM->>WSM: Registry.remove(connection_id)
            WSM->>WSM: SubscriptionManager.unsubscribe_all(connection_id)
        end
    end
```

## Message format

```json
// Event notification (example payload)
{
    "type": "event",
    "chain_name": "supply_chain",
    "data": {
        "entity_id": "product-SKU-001",
        "event": "quality_check",
        "event_type": "quality_check",
        "event_id": "...",
        "details": { "check_result": "passed" }
    },
    "optimized": true,
    "timestamp": "2026-10-09T12:00:00"
}
```

The message means that the ledger accepted and journaled the event. Read `GET /api/ledger/chains/{chain_name}/events/status` to confirm that a block contains it. For an event with an off-chain payload, `data` carries the CID fields instead of the payload.

## Step-by-step breakdown

| Step | Description |
|:-----|:------------|
| 1. Upgrade | Connect to `/ws`, optionally passing `chain_name` as a query parameter |
| 2. Capacity check | Reject if `active_connections >= max_connections` (default 1000) |
| 3. Register | `ConnectionRegistry.add()` stores connection by `connection_id` |
| 4. Subscribe | `SubscriptionManager.subscribe_to_chain()` links connection to chain |
| 5. Optional filter | Subscriptions with non-empty `event_types` only receive messages with a matching identifiable event type; empty subscriptions receive all chain events. A new subscription replaces the previous one. |
| 6. Broadcast | A new submission calls `broadcast_event()` for a Sub-Chain or `broadcast_channel_event()` for a channel. |
| 7. Ping loop | An asyncio task sends JSON pings every 30s; send failures or a 10s send timeout cause disconnection |

## Error handling

| Condition | Behavior |
|:----------|:---------|
| Max connections reached | `WebSocketManager.connect()` raises an exception; the endpoint logs it and closes the connection with code `1008`. |
| Authentication or read access is missing | The connection is refused with code `1008` before it is accepted. |
| More than 60 messages in 10 seconds | The server sends `Rate limit exceeded` and ends the message loop, which removes the subscription. |
| Message longer than 65,536 characters | The server replies `Message too large` and ignores the message. |
| Client disconnects unexpectedly | `ConnectionRegistry.remove()` called on next send failure |
| Send to stale connection fails | Exception caught, `disconnect()` called, connection removed |
| Broadcast to empty subscriber list | No-op, no error |

## Key classes and methods

| Step | Class / Method | File |
|:-----|:--------------|:-----|
| Singleton manager | `ws_manager` | `api/websocket/manager.py` |
| Connect | `WebSocketManager.connect()` | `api/websocket/manager.py` |
| Disconnect | `WebSocketManager.disconnect()` | `api/websocket/manager.py` |
| Subscribe | `WebSocketManager.subscribe()` | `api/websocket/manager.py` |
| Send a custom message | `WebSocketManager.broadcast_to_chain()` | `api/websocket/manager.py` |
| Broadcast event | `WebSocketManager.broadcast_event()`, `WebSocketManager.broadcast_channel_event()` | `api/websocket/manager.py` |
| Ping loop | `PingLoopRunner` | `api/websocket/handlers.py` |
| Message builder | `build_event_message()` | `api/websocket/builders.py` |
| Connection store | `ConnectionRegistry` | `api/websocket/registry.py` |

## Related

- [Event Submission](./event-submission.md): the ledger pipeline behind each event message
