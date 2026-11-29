---
title: "Module đồng thuận"
description: "Hoàn tất block PoA, xác minh block PoF cũ và ordering event cục bộ."
icon: material/handshake
---

# Module đồng thuận (`hierachain/consensus/*`)

## Phạm vi

Module cung cấp đồng thuận PoA và ordering event cục bộ. Module cũng giữ cơ chế block PoF cũ luân phiên leader. Chia sẻ dưới quyền bên phát hành nằm ở [luồng federation phân cấp](../consensus/pof.md).

## Thành phần

| Thành phần | Hành vi | Tham chiếu |
|:-----------|:--------|:-----------|
| Ordering Service | Ghi nhật ký, xếp hàng, chứng nhận và gom lô sự kiện cục bộ; ký và lưu khối trước khi xếp hàng cho consumer | [Ordering](../consensus/ordering.md) |
| PoA | Kiểm tra thành viên authority đã đăng ký, chữ ký khối và giãn cách timestamp tùy chọn | [PoA](../consensus/poa.md) |
| PoF cũ | Kiểm tra thành viên, leader theo lịch và chữ ký của leader. Xác minh quorum là helper riêng. | [Xác minh block cũ](../workflows/consensus_mechanisms.md) |

Khôi phục ordering dùng nhật ký cục bộ bền vững. Nó không bầu chọn cụm orderer nhân bản hay tự động chuyển dịch vụ khi lỗi.

## Luồng ordering

```mermaid
graph TD
    A[Event Submission] --> B[Journal and Queue]
    B --> C[Certification and Batching]
    C --> D[PoA Finalizer]
    D --> E[Sign Header and Persist Block]
    E --> F[Commit Queue]
    F --> G[Sub-Chain Consumer and WorldState]
```

ID lần gửi xác nhận nhật ký/hàng đợi đã tiếp nhận. Consumer xác thực và áp dụng khối đã lưu sau đó; phản hồi tiếp nhận không xác nhận khối đã hoàn tất.

## Cấu hình phân cấp

MainChain và Sub-Chain mặc định dùng PoA. Cấu hình MainChain bằng `HRC_MAINCHAIN_CONSENSUS` hoặc biến dự phòng `HRC_CONSENSUS_TYPE`. Môi trường phát triển và kiểm thử có thể chọn cơ chế cũ `proof_of_federation`, kể cả qua `config` Python của Sub-Chain.

Cấp danh tính ký đầy đủ và khóa block tin cậy trước khi tạo chain. Xác minh PoF cũ cũng cần thống nhất danh sách validator và khóa công khai. Xem [Cơ chế đồng thuận](../workflows/consensus_mechanisms.md) và [Bắt đầu nhanh](../getting-started/quickstart.md).

## Liên quan

* [Module phân cấp](./hierarchical.md)
* [Mạng](./network.md)
* [Giảm thiểu lỗi](./error-mitigation.md)
