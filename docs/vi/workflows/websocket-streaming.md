---
title: "Luồng dữ liệu WebSocket"
description: "Giao thức đăng ký và đẩy event thời gian thực khi ledger tiếp nhận event mới."
icon: material/connection
---

# Luồng dữ liệu WebSocket thời gian thực

## Tổng quan

WebSocket API tiếp nhận đăng ký theo dõi chain và channel. Khi nhận event mới, Sub-Chain gọi `broadcast_event()` và channel gọi `broadcast_channel_event()`. Subscription có `event_types` khác rỗng chỉ nhận thông điệp có loại event nhận diện được và khớp; subscription rỗng nhận mọi event của chain. Kết nối đăng ký `all` nhận event của mọi chain mà nó có quyền đọc, nhưng không nhận event của channel. Lần gửi trùng dùng lại ID event và không phát thêm thông báo. Mỗi lần phát event của channel, WebSocket kiểm tra chính sách đọc hiện tại của thành viên đã xác thực, kể cả khi Sub-Chain có cùng tên. Server không thông báo khi block được commit; ứng dụng chạy trong cùng tiến trình có thể tự gửi message bằng `broadcast_to_chain()`. Tác vụ ping asyncio loại bỏ kết nối khi gửi thất bại hoặc vượt thời gian chờ.

`WebSocketManager` là singleton (`ws_manager`) được các route dùng chung trong một tiến trình API. Mỗi worker có sổ đăng ký kết nối riêng.

## Biểu đồ luồng: vòng đời kết nối và broadcast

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

## Biểu đồ luồng: vòng lặp ping và dọn dẹp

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

## Định dạng thông điệp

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

Message này nghĩa là ledger đã tiếp nhận event và ghi journal. Hãy đọc `GET /api/ledger/chains/{chain_name}/events/status` để xác nhận event đã nằm trong block. Với event có payload off-chain, `data` chứa các trường CID thay cho payload.

## Các bước chi tiết

| Bước | Mô tả |
|:-----|:------------|
| 1. Upgrade | Kết nối đến `/ws`, có thể truyền tham số truy vấn `chain_name` |
| 2. Kiểm tra giới hạn | Từ chối nếu `active_connections >= max_connections` (mặc định 1000). |
| 3. Đăng ký | `ConnectionRegistry.add()` lưu kết nối theo `connection_id`. |
| 4. Đăng ký chuỗi | `SubscriptionManager.subscribe_to_chain()` liên kết kết nối với chuỗi. |
| 5. Bộ lọc tùy chọn | Subscription có `event_types` khác rỗng chỉ nhận thông điệp có loại event nhận diện được và khớp; subscription rỗng nhận mọi event của chain. Subscription mới thay thế subscription trước đó. |
| 6. Broadcast | Khi nhận event mới, API gọi `broadcast_event()` cho Sub-Chain hoặc `broadcast_channel_event()` cho channel. |
| 7. Vòng lặp ping | Tác vụ asyncio gửi ping JSON mỗi 30 giây; gửi thất bại hoặc hết thời gian chờ gửi 10 giây sẽ ngắt kết nối |

## Xử lý lỗi

| Tình huống | Hành vi |
|:----------|:---------|
| Vượt giới hạn kết nối | `WebSocketManager.connect()` phát sinh exception; endpoint ghi log và đóng kết nối với mã `1008`. |
| Thiếu xác thực hoặc quyền đọc | Kết nối bị từ chối với mã `1008` trước khi được chấp nhận. |
| Hơn 60 message trong 10 giây | Server gửi `Rate limit exceeded` rồi kết thúc vòng lặp message, qua đó xóa subscription. |
| Message dài hơn 65.536 ký tự | Server trả `Message too large` và bỏ qua message. |
| Client ngắt đột ngột | `ConnectionRegistry.remove()` được gọi ở lần gửi lỗi tiếp theo |
| Gửi lỗi do kết nối hỏng | Bắt exception, gọi `disconnect()`, xóa khỏi Registry |
| Broadcast khi không có subscriber | Bỏ qua (No-op), không lỗi |

## Lớp và phương thức chính

| Bước | Lớp / Phương thức | Tệp |
|:-----|:--------------|:-----|
| Singleton | `ws_manager` | `api/websocket/manager.py` |
| Tạo kết nối | `WebSocketManager.connect()` | `api/websocket/manager.py` |
| Ngắt kết nối | `WebSocketManager.disconnect()` | `api/websocket/manager.py` |
| Đăng ký | `WebSocketManager.subscribe()` | `api/websocket/manager.py` |
| Gửi message riêng | `WebSocketManager.broadcast_to_chain()` | `api/websocket/manager.py` |
| Phát sự kiện mới | `WebSocketManager.broadcast_event()`, `WebSocketManager.broadcast_channel_event()` | `api/websocket/manager.py` |
| Vòng lặp ping | `PingLoopRunner` | `api/websocket/handlers.py` |
| Xây dựng thông điệp | `build_event_message()` | `api/websocket/builders.py` |
| Kho kết nối | `ConnectionRegistry` | `api/websocket/registry.py` |

## Liên quan

- [Gửi sự kiện](./event-submission.md): pipeline ledger phía sau mỗi message event
