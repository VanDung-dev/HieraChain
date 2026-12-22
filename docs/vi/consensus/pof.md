---
title: "Proof of Federation (PoF)"
description: "Luồng chia sẻ PoF dưới quyền bên phát hành: hết hạn và thu hồi phiên bản phát hành từ Sub-Chain PoA."
---

# Proof of Federation (PoF)

PoF ghi nhận quyết định chia sẻ giữa các tổ chức. Sub-Chain PoA của bên phát hành neo phiên bản nguồn. Bên phát hành ký bản công bố chứa block nguồn và digest của gói mã hóa, rồi ký quyền dành riêng cho một tổ chức nhận. Mỗi quyền xác định `view`, `import` hoặc cả hai, cùng thời điểm hết hạn dạng Unix UTC tính bằng giây. Gateway của bên phát hành giữ và truyền gói mã hóa qua kênh có kiểm soát truy cập hiện có.

## Thiết lập

1. Tạo một business channel lưu bền vững chỉ có tổ chức phát hành và đặt `HRC_FEDERATION_CHANNEL` thành ID của channel trên API bên phát hành. Các worker dùng chung ledger sử dụng cùng danh tính ký đã được tin cậy.
2. Gán quyền `write` trực tiếp trên từng Sub-Chain PoA nguồn cho tổ chức phát hành. Cấp scope API `federation:manage` cho quản trị viên của tổ chức đó.
3. Đăng ký tổ chức nhận và người dùng được phép trên hệ thống bên phát hành. Cấp scope `federation:access` cho họ. Cấu hình khóa công khai tin cậy của bên phát hành trong ứng dụng nhận và cung cấp khóa Ed25519 ký biên nhận của bên nhận khi cấp quyền.

## Vòng đời API

Các route dùng tiền tố `/api/business/federation`.

| Method và path | Mục đích |
|---|---|
| `POST /publications` | Công bố `publication_id`, `chain_name`, `block_index` và `artifact_digest` |
| `POST /grants` | Cấp `grant_id`, `publication_id`, `recipient_org`, `recipient_public_key`, `operations` và `expires_at` |
| `GET /issued-grants/{grant_id}` | Quản trị viên bên phát hành xem trạng thái và biên nhận |
| `GET /grants/{grant_id}` | Bên nhận được cấp quyền xem trạng thái và biên nhận |
| `POST /grants/{grant_id}/authorize` | Lấy quyết định có chữ ký của bên phát hành cho `operation`, `artifact_digest` và `challenge` UUID mới |
| `POST /revocations` | Thu hồi một quyền hoặc rút phiên bản đối với mọi quyền bằng `target` và `target_id` |
| `POST /grants/{grant_id}/receipts` | Ghi biên nhận `received` hoặc `revocation_received` do bên nhận ký, dùng `kind`, `reference` và `signature` |

ID bản công bố và ID quyền là UUID. Digest là SHA-256 dạng hex. Giữ nguyên ID khi gửi lại yêu cầu. Rút phiên bản chặn việc cấp quyền mới cho phiên bản đó. Thu hồi chặn quyền tương ứng ngay cả khi biên nhận chưa tới. Bên phát hành ghi các bản ghi có chữ ký nối với nhau bằng digest vào storage bền vững của channel trước khi trả thành công. Thu hồi có hiệu lực ngay khi đã lưu, kể cả khi bản ghi còn chờ vào block hoàn tất. Khi cấp phép, bên phát hành làm mới trạng thái và từ chối nếu không đọc hoặc xác minh được dữ liệu. Bên nhận dùng khóa của mình để ký dữ liệu từ `receipt_message()`. Tham chiếu là digest của quyền đã ký đối với `received` hoặc digest của quyết định thu hồi đã ký đối với `revocation_received`.

## Bản sao và sử dụng khi offline

Bản sao gồm gói dữ liệu, bản công bố đã ký và quyền đã ký. Cả hai client Python SDK cung cấp `authorize_federated_copy()`. SDK xác minh chữ ký và digest của gói dữ liệu, yêu cầu bên phát hành ký quyết định mới rồi đối chiếu phản hồi với challenge của lần sử dụng đó. Gateway và hệ thống nhập dữ liệu phải kiểm tra trước khi bàn giao hoặc dùng bản sao. Khi bên phát hành offline, quyền hiện hành của bản sao chưa được xác minh. Ứng dụng chặn lần sử dụng nếu kiểm tra thất bại.

Khi kết nối lại, bên nhận có thể lấy trạng thái hiện tại và ký xác nhận đã nhận thông báo thu hồi. Biên nhận `received` đến muộn bổ sung lịch sử kiểm toán, quyền vẫn bị thu hồi hoặc phiên bản vẫn bị rút. Bản rõ được lưu ngoài ứng dụng tích hợp nằm dưới quyền kiểm soát của bên nhận. Biên nhận thu hồi xác nhận bên nhận đã nhận thông báo.

Ví dụ, tổ chức A chia sẻ một trích đoạn đã mã hóa với B. B có thể giữ bản sao gói mã hóa cùng các bản ghi có chữ ký khi mất kết nối. Nếu A rút phiên bản trong thời gian đó, SDK không lấy được quyết định cấp phép mới khi ngoại tuyến, và bên phát hành từ chối yêu cầu cấp phép tiếp theo sau khi B kết nối lại. Bản sao vẫn tham chiếu bản công bố và grant gốc của A.

Channel của bên phát hành lưu quyết định có chữ ký và digest. Dữ liệu lâm sàng và mã định danh bệnh nhân đi qua kênh trao đổi bảo mật riêng. PoF xác nhận bên phát hành công bố gói đã chọn từ một block nguồn cụ thể. Ứng dụng cần bằng chứng độc lập cho từng trường sử dụng một cơ chế cam kết riêng.

## Lớp liên kết PoF

Trang này mô tả luồng chia sẻ. [Lớp liên kết PoF trên PoA](./pof-linking.md) riêng biệt nối các node PoA qua endorsement của leader luân phiên và kiểm tra quorum được thêm trên các block đã ký bằng PoA của từng node. Production dùng PoA làm đồng thuận nội bộ của từng node và bật luồng chia sẻ này trên các Sub-Chain PoA bằng `HRC_FEDERATION_CHANNEL`.
