---
title: "Cơ chế đồng thuận"
description: "Tạo block PoA và xác minh block PoF cũ trong HieraChain."
icon: material/sync
---

# Cơ chế đồng thuận

## Lựa chọn runtime

MainChain chọn `HRC_MAINCHAIN_CONSENSUS` và dùng `HRC_CONSENSUS_TYPE` khi chưa đặt biến chính. MainChain và Sub-Chain mặc định dùng PoA. Selector block cũ `proof_of_federation` có trong môi trường phát triển và kiểm thử. [Luồng chia sẻ PoF](../consensus/pof.md) chạy trên các Sub-Chain PoA.

## So sánh triển khai

| Thuộc tính | PoA | Đồng thuận block PoF cũ |
|------------|-----|-----|
| Runtime hierarchy | Mặc định MainChain/Sub-Chain | Chọn federation rõ ràng |
| Signer finalization | Authority đã đăng ký | Validator đã đăng ký; validation buộc đúng leader nếu bật rotation |
| Interval mặc định | 0.0 giây | 5.0 giây |
| Kiểm tra giãn cách timestamp | Ít nhất nửa interval dương | Ít nhất 80% interval (mặc định 4 giây) |
| Thành viên | Ít nhất một authority | `min_validators=3` để tạo block |
| ZK | Xác minh tùy chọn dùng chung | Xác minh tùy chọn dùng chung |

## Ordering và độ bền dữ liệu

`SubChain.add_event()` ghi journal và đưa event vào hàng đợi. Ordering gom event, finalize đồng thuận, ký header và lưu block trước khi đưa vào commit queue. Consumer Sub-Chain xác minh và áp dụng block đã commit mà không ghi lại. Xác nhận gửi event xảy ra trước finality. Ordering Sub-Chain mặc định dùng 50 event và batch timeout 1 giây; thời gian chờ này độc lập với giãn cách block PoA. Khi `block_interval` PoA dương, bước tạo block chờ thêm một khoảng riêng trước khi lấy commit lock, để block tạo ra đáp ứng ngưỡng nửa interval của validator.

Nếu storage chưa xác nhận ghi, watchdog gửi lại đúng block đã ký trước khi replay journal. Block được đưa vào commit queue sau khi storage chấp nhận lần ghi lại. Sau khi dừng, `OrderingService.start()` mở lại storage và các journal rồi xác thực toàn bộ lịch sử đã lưu trước khi nhận event mới. Các adapter SQL từ chối dọn dữ liệu theo tuổi để giữ lịch sử block đã ký và các proof của ledger.

Khi dừng Ordering, bước chờ giãn cách block kết thúc và event đã nhận vẫn nằm trong journal để replay. Khi có storage bền vững, MainChain xác minh block đọc lại từ storage trước khi công bố block hoặc dọn các event đang chờ. Nếu chưa xác nhận được lần ghi, lần thử lại dùng đúng block đã ký.

## Xác minh block PoF cũ

`get_current_leader(index)` dùng danh sách validator đã sắp xếp và `index % count`. `validate_block()` kiểm tra cấu trúc, giãn cách timestamp, identity leader, chữ ký leader trên payload dựng lại trước finalization, và bước ZK tùy chọn dùng chung. Dù tên là `_verify_block_quorum()`, hàm này kiểm tra một chữ ký leader. `verify_quorum_signatures()` kiểm tra riêng chữ ký của các validator khác nhau với ngưỡng mặc định `floor(2n/3)+1`; đường finalize/validate block thông thường không thu thập hoặc bắt buộc quorum đó. Class này chưa triển khai failover leader tự động.

Đăng ký public key thật của validator. Nếu bỏ `public_key` khi gọi `add_validator()`, class tạo khóa không thuộc validator từ xa; không dùng cách này để cấp cấu hình mạng.

## Giới hạn ZK

`HRC_ENABLE_ZK_PROOFS=false` tắt kiểm tra ZK dùng chung. Nếu bật, xử lý proof thiếu còn phụ thuộc `HRC_ZK_REQUIRED_MAINCHAIN`. Bộ xác minh block PoF cũ dùng cùng cấu hình ZK. Mock proof là fixture phát triển có thể tự tạo; tạo/xác minh `production` chưa triển khai. Block có chữ ký và Merkle anchor vẫn là các cơ chế toàn vẹn riêng.

## Cấu hình

```dotenv
HRC_MAINCHAIN_CONSENSUS=proof_of_authority
HRC_BLOCK_INTERVAL=0.0
HRC_ENABLE_ZK_PROOFS=false
HRC_ZK_REQUIRED_MAINCHAIN=false
```

Class PoF cũ mặc định dùng `block_interval` 5 giây trên instance. `HRC_BLOCK_INTERVAL` điều khiển giãn cách PoA.

## Liên quan

* [PoA](../consensus/poa.md) · [PoF](../consensus/pof.md)
* [Gửi event](event-submission.md) · [Neo proof](proof-anchoring.md)
