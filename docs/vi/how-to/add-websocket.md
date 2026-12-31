---
title: "Sử dụng WebSocket"
description: "Hướng dẫn kết nối thời gian thực với HieraChain qua giao thức WebSocket: đăng ký sự kiện, nhận thông báo block mới và các ví dụ mã nguồn client."
icon: material/connection
---

# Sử dụng WebSocket

## Mục đích

Kết nối WebSocket tới HieraChain để nhận event từ các subscription được cấp quyền. Sub-Chain gọi `broadcast_event()` và channel gọi `broadcast_channel_event()`. Server không thông báo khi block được commit. Xem [Workflow WebSocket](../workflows/websocket-streaming.md).

## Kết nối WebSocket

### Endpoint

Kết nối tới `/ws`; có thể truyền `chain_name` qua query parameter để chọn chain khi kết nối:

```
ws://localhost:2661/ws?chain_name=supply_chain
```

Khi không có query parameter `chain_name`, kết nối dùng subscription `all`. Subscription này nhận event của mọi chain mà bên gọi có quyền đọc. Event của channel chỉ tới các kết nối đăng ký đúng ID channel đó:

```
ws://localhost:2661/ws
```

Khi bật xác thực API key, gửi header API key đã cấu hình (mặc định `X-API-Key`) trong WebSocket handshake. Khóa cần cả quyền `chains` và `events` khi kết nối và ở mỗi lần đăng ký. Ví dụ trình duyệt dưới đây dùng cho dev/test đã tắt xác thực; `WebSocket` gốc của trình duyệt không hỗ trợ header handshake tùy chỉnh.

Endpoint HTTP `GET /ws/status` cần quyền `chains` khi bật xác thực vì thống kê chứa tên chain và số subscriber.

### Định dạng Tin nhắn

Tất cả các tin nhắn trao đổi đều ở định dạng JSON.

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

Server cũng gửi message JSON `ping` mỗi 30 giây; client không cần trả lời. Client được gửi tối đa 60 message trong 10 giây và 65.536 ký tự mỗi message. Vượt tần suất này sẽ kết thúc kết nối.

## Ví dụ: JavaScript Client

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

## Ví dụ: Python Client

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

## Ví dụ: Rust Client (tokio-tungstenite)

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

## Trạng thái Kết nối

Kiểm tra số lượng kết nối đang hoạt động:

```bash
curl http://localhost:2661/ws/status
```

Phản hồi mẫu:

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

## Xử lý lỗi thường gặp

| Lỗi | Nguyên nhân | Cách xử lý |
|------|-------------|------------|
| Kết nối bị từ chối | Server chưa chạy | Chạy `python -m hierachain` |
| Không nhận thông điệp ledger | Subscription trỏ tới chain khác, loại event không khớp hoặc key không có quyền đọc | Kiểm tra phản hồi `subscribed`, bộ lọc `event_types` và quyền tổ chức trên chain |
| Mất kết nối đột ngột | Server khởi động lại | Cho client tự kết nối lại |

## Liên quan

* API Module: [API](../modules/api.md)
* Tài liệu API Ledger: [API Ledger](../reference/api-ledger.md)
* Mã nguồn WebSocket: `hierachain/api/websocket/manager.py`, `hierachain/api/websocket/endpoints.py`
