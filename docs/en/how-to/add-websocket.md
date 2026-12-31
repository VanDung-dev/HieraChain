---
title: "Using WebSocket"
description: "Guide to real-time connection with HieraChain via WebSocket: subscribe to events, receive new block notifications, and client examples."
icon: material/connection
---

# Using WebSocket

## Purpose

Connect to HieraChain over WebSocket to receive events from authorized subscriptions. Sub-Chain submissions call `broadcast_event()` and channel submissions call `broadcast_channel_event()`. The server does not announce block commits. See [WebSocket workflow](../workflows/websocket-streaming.md).

## WebSocket connection

### Endpoint

Connect to `/ws`; optionally pass `chain_name` as a query parameter to select a chain when connecting:

```
ws://localhost:2661/ws?chain_name=supply_chain
```

Without a `chain_name` query parameter, the connection uses the `all` subscription. It receives the events of every chain the caller may read. Channel events reach only connections subscribed to that channel ID:

```
ws://localhost:2661/ws
```

When API-key authentication is enabled, include the configured API-key header (default `X-API-Key`) in the WebSocket handshake. The key needs both `chains` and `events` permissions for the connection and for every subscription. The browser example below applies to dev/test setups with authentication disabled; browser-native `WebSocket` does not support setting custom handshake headers.

The HTTP `GET /ws/status` endpoint requires `chains` permission when authenticated, because its statistics include chain names and subscriber counts.

### Message format

All messages are JSON.

Client → Server:

```json
// Subscribe to all events from a chain
{"type": "subscribe", "chain_name": "supply_chain"}

// Subscribe to specific event type
{"type": "subscribe", "chain_name": "supply_chain", "event_types": ["production_complete"]}

// Return to the default 'all' subscription
{"type": "unsubscribe"}

// Keep-alive ping
{"type": "ping", "timestamp": 1234567890}
```

Server → Client:

```json
// First message after the connection opens
{"type": "connected", "connection_id": "...", "message": "Connected to HieraChain WebSocket", "chain_name": "supply_chain"}

// Subscription confirmed
{"type": "subscribed", "chain_name": "supply_chain", "event_types": ["production_complete"]}

// Event notification
{"type": "event", "chain_name": "supply_chain", "data": {"entity_id": "...", "event": "production_complete"}, "optimized": true, "timestamp": "2026-10-09T12:00:00"}

// Pong response
{"type": "pong", "timestamp": 1234567890}

// Error
{"type": "error", "message": "Failed to subscribe"}
```

The server also sends JSON `ping` messages every 30 seconds; no reply is needed. A client may send at most 60 messages in 10 seconds and 65,536 characters per message. Going over the rate ends the connection.

## Example: JavaScript Client

```javascript
// Connect WebSocket
const ws = new WebSocket('ws://localhost:2661/ws?chain_name=supply_chain');

// Handle connection
ws.onopen = () => {
  console.log('✅ Connected to HieraChain WebSocket');

  // Narrow the subscription to one event type; a new subscription replaces the previous one
  ws.send(JSON.stringify({
    type: 'subscribe',
    chain_name: 'supply_chain',
    event_types: ['production_complete']
  }));
};

// Receive messages
ws.onmessage = (event) => {
  const data = JSON.parse(event.data);

  switch (data.type) {
    case 'event':
      console.log('📝 New event:', data.data.event);
      break;
    case 'pong':
      console.log('💚 Pong received');
      break;
    case 'error':
      console.error('❌ Error:', data.message);
      break;
  }
};

// Handle errors
ws.onerror = (error) => {
  console.error('WebSocket error:', error);
};

// Handle close
ws.onclose = () => {
  console.log('🔌 Disconnected');
};

// Keep-alive: send ping every 30 seconds
setInterval(() => {
  if (ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'ping', timestamp: Date.now() }));
  }
}, 30000);
```

## Example: Python Client

```python
import asyncio
import websockets
import json

async def listen():
    uri = "ws://localhost:2661/ws?chain_name=supply_chain"

    async with websockets.connect(uri) as ws:
        # Subscribe to chain
        await ws.send(json.dumps({
            "type": "subscribe",
            "event_types": ["production_complete"],
            "chain_name": "supply_chain"
        }))

        # Listen for messages
        async for message in ws:
            data = json.loads(message)

            if data["type"] == "event":
                print(f"📝 New event: {data['data']['event']}")
            elif data["type"] == "pong":
                print("💚 Pong")

asyncio.run(listen())
```

## Example: Rust Client (tokio-tungstenite)

```rust
use tokio_tungstenite::{connect_async, tungstenite::Message};
use futures_util::{SinkExt, StreamExt};

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let url = "ws://localhost:2661/ws?chain_name=supply_chain";
    let (ws_stream, _) = connect_async(url).await?;
    let (mut write, mut read) = ws_stream.split();

    // Subscribe to chain
    let msg = serde_json::json!({
        "type": "subscribe",
        "event_types": ["production_complete"],
        "chain_name": "supply_chain"
    });
    write.send(Message::Text(msg.to_string().into())).await?;

    // Listen
    while let Some(msg) = read.next().await {
        if let Message::Text(text) = msg? {
            let data: serde_json::Value = serde_json::from_str(&text)?;
            println!("Received: {:?}", data);
        }
    }

    Ok(())
}
```

## Connection health

Check connection count:

```bash
curl http://localhost:2661/ws/status
```

Response:

```json
{
  "status": "running",
  "stats": {
    "total_connections": 5,
    "max_connections": 1000,
    "chains": {
      "supply_chain": 3,
      "orders": 2
    },
    "event_types_count": 1
  }
}
```

## Common error handling

| Error | Cause | Solution |
|------|-------------|------------|
| Connection refused | Server not running | Run `python -m hierachain` |
| No ledger messages received | Subscription names another chain, the event type does not match, or the key has no read access | Check the `subscribed` reply, the `event_types` filter and the chain's organization access |
| Sudden disconnect | Server restart | Auto-reconnect in client |

## Related

* API Module: [API](../modules/api.md)
* API Ledger Reference: [API Ledger](../reference/api-ledger.md)
* WebSocket Source: `hierachain/api/websocket/manager.py`, `hierachain/api/websocket/endpoints.py`
