---
title: "Cơ chế đồng thuận"
description: "Tạo block PoA và xác minh liên kết PoF trong HieraChain."
icon: material/sync
---

# Cơ chế đồng thuận

## Lựa chọn runtime

MainChain chọn `HRC_MAINCHAIN_CONSENSUS` và dùng `HRC_CONSENSUS_TYPE` khi chưa đặt biến chính. MainChain mặc định dùng PoA. Chọn `proof_of_federation` cho phép nhiều node cùng thống nhất một MainChain ([Lớp liên kết PoF trên PoA](../consensus/pof-linking.md)). Sub-Chain luôn dùng PoA. [Luồng chia sẻ PoF](../consensus/pof.md) chạy trên các Sub-Chain PoA.

## So sánh triển khai

| Thuộc tính | PoA | Lớp liên kết PoF trên PoA |
|------------|-----|-----|
| Nơi dùng | MainChain (mặc định) và mọi Sub-Chain | MainChain, khi được chọn |
| Leader không hoạt động | Một writer duy nhất; người vận hành thay thế | Thành viên kế tiếp thay sau lượt 10 giây |
| Signer finalization | Authority đã đăng ký | Thành viên đang tới lượt; quorum bỏ phiếu trước khi block được chốt |
| Interval mặc định | 0.0 giây | 5.0 giây |
| Kiểm tra giãn cách timestamp | Ít nhất nửa interval dương | Ít nhất 80% interval (mặc định 4 giây) |
| Thành viên | Ít nhất một authority | Ít nhất ba thành viên; từ bốn trở lên để chịu được một node dừng |

## Ordering và độ bền dữ liệu

`SubChain.add_event()` ghi journal và đưa event vào hàng đợi. Ordering gom event, finalize đồng thuận, ký header và lưu block trước khi đưa vào commit queue. Consumer Sub-Chain xác minh và áp dụng block đã commit mà không ghi lại. Xác nhận gửi event xảy ra trước finality. Ordering Sub-Chain mặc định dùng 50 event và batch timeout 1 giây; thời gian chờ này độc lập với giãn cách block PoA. Khi `block_interval` PoA dương, bước tạo block chờ thêm một khoảng riêng trước khi lấy commit lock, để block tạo ra đáp ứng ngưỡng nửa interval của validator.

Nếu storage chưa xác nhận ghi, watchdog gửi lại đúng block đã ký trước khi replay journal. Block được đưa vào commit queue sau khi storage chấp nhận lần ghi lại. Sau khi dừng, `OrderingService.start()` mở lại storage và các journal rồi xác thực toàn bộ lịch sử đã lưu trước khi nhận event mới. Các adapter SQL từ chối dọn dữ liệu theo tuổi để giữ lịch sử block đã ký và các proof của ledger.

Khi dừng Ordering, bước chờ giãn cách block kết thúc và event đã nhận vẫn nằm trong journal để replay. Khi có storage bền vững, MainChain xác minh block đọc lại từ storage trước khi công bố block hoặc dọn các event đang chờ. Nếu chưa xác nhận được lần ghi, lần thử lại dùng đúng block đã ký.

## Xác minh liên kết PoF

`get_current_leader(index, view)` dùng danh sách validator đã sắp xếp và `(index + view) % count`, với view là số lượt 10 giây đã qua kể từ block trước. `validate_block()` kiểm tra cấu trúc, liên kết previous-hash, tính liên tục của height, giãn cách timestamp, timestamp không vượt đồng hồ cục bộ quá 300 giây (`max_clock_drift_seconds`), số validator tối thiểu, identity leader và chữ ký leader trên payload dựng lại trước finalization. Kiểm tra quorum đếm các endorsement hợp lệ khác nhau với ngưỡng `floor(2n/3)+1` trên thành viên có hiệu lực tại height của block, và endorsement đầu tiên phải đến từ leader của lượt đó. Một endorsement không hợp lệ không còn làm mất hiệu lực một quorum hợp lệ khác, và endorsement giả bị loại trong lúc thu thập. Block đã niêm phong còn cần hai vòng phiếu đủ quorum mới được chốt. Finalize thiếu đường leader/khóa/quorum hợp lệ sẽ gây lỗi thay vì tạo block chưa ký. Chữ ký endorsement dùng định dạng thông điệp có phiên bản, còn chữ ký định dạng cũ chỉ được chấp nhận khi đặt `HRC_POF_ALLOW_LEGACY_SIGNATURES=true` cho các block lịch sử.

Đăng ký khóa công khai Ed25519 hợp lệ cho từng validator. Khóa là bắt buộc và phải duy nhất trong federation; thay đổi thành viên áp dụng từ một height tường minh và không ghi lại các height trước đó. Xem [Lớp liên kết PoF trên PoA](../consensus/pof-linking.md) để biết cấu hình selector và validator.

## Cấu hình

```dotenv
HRC_MAINCHAIN_CONSENSUS=proof_of_authority
HRC_BLOCK_INTERVAL=0.0
```

Triển khai liên kết PoF mặc định dùng `block_interval` 5 giây trên instance. `HRC_BLOCK_INTERVAL` điều khiển giãn cách PoA.

## Liên quan

* [PoA](../consensus/poa.md) · [Chia sẻ PoF](../consensus/pof.md) · [Lớp liên kết PoF trên PoA](../consensus/pof-linking.md)
* [Gửi event](event-submission.md) · [Neo proof](proof-anchoring.md)
