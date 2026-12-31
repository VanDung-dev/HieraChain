---
title: "Lớp liên kết PoF trên PoA"
description: "PoF cho MainChain: nhiều node cùng thống nhất từng block, với leader luân phiên và được thay khi không hoạt động."
---

# Lớp liên kết PoF trên PoA

PoA là cơ chế đồng thuận nội bộ chính của từng node và chain: PoA đảm nhiệm việc tạo và sắp xếp block cục bộ, cùng việc ký của creator theo danh tính authority riêng của node. Mỗi node leader giữ ledger cục bộ đã ký bằng PoA của riêng mình.

PoF là lớp liên kết nằm trên các node PoA đó. PoF nối các node PoA với nhau qua leader luân phiên theo height của block và các endorsement quorum từ các node leader. Endorsement PoF là bổ sung cho chữ ký creator PoA trên block, không bao giờ thay thế chữ ký đó.

Chọn `proof_of_federation` cho MainChain sẽ khiến các node đã cấu hình cùng giữ một MainChain giống hệt nhau, ở mọi môi trường kể cả production. Block chỉ được chốt sau khi đủ quorum node bỏ phiếu, và node khác sẽ thay khi leader theo lịch không hoạt động. Sub-Chain luôn dùng PoA trên node của nó.

[Luồng chia sẻ PoF](./pof.md) là một ứng dụng nghiệp vụ riêng: bên phát hành công bố một phiên bản từ Sub-Chain PoA và cấp quyền truy cập có thời hạn qua channel bền vững của bên phát hành được bật bằng `HRC_FEDERATION_CHANNEL`. Chia sẻ quyết định ai được dùng phiên bản đã công bố; lớp liên kết PoF endorse block giữa các node.

## Cấu hình selector

* Đồng thuận MainChain được chọn bằng `HRC_MAINCHAIN_CONSENSUS`, dùng dự phòng `HRC_CONSENSUS_TYPE`. Đặt một trong hai biến thành `proof_of_federation` sẽ chọn PoF làm loại đồng thuận riêng của chain.
* Sub-Chain chỉ nhận `proof_of_authority`; `consensus_type` khác gây `ValueError`.
* `proof_of_authority` vẫn là đồng thuận nội bộ mặc định khi không biến nào chọn PoF. Các endpoint giữa node `POST /internal/pof/status`, `/endorse`, `/vote` và `/append` được đăng ký ở mọi môi trường và trả HTTP 503 cho tới khi cấu hình credential truyền tải.

## Cấu hình validator

Các node leader được cấu hình qua biến môi trường `HRC_POF_VALIDATORS` dưới dạng đối tượng JSON lấy validator ID làm khóa. Mỗi mục yêu cầu một `public_key` Ed25519 hợp lệ dạng hex và có thể đặt `base_url`. Mục cũng có thể đặt trường `transport_token` tùy chọn riêng cho từng peer; khi mục không có trường này, biến môi trường `HRC_POF_TRANSPORT_TOKEN` được dùng làm credential truyền tải dự phòng. Ở node nhận, credential riêng theo peer chỉ được chấp nhận cho mục leader của chính node đó hoặc mục leader đang yêu cầu, nên credential của một validator không thể xác thực request cho validator khác.

```dotenv
HRC_POF_VALIDATORS={"node_a":{"public_key":"<hex Ed25519 public key>","base_url":"https://node-a.example.com","transport_token":"<per-peer credential>"},"node_b":{"public_key":"<hex Ed25519 public key>","base_url":"https://node-b.example.com"}}
HRC_POF_TRANSPORT_TOKEN=<fallback transport credential>
```

Khóa công khai của validator là bắt buộc và duy nhất trong federation: khóa thiếu hoặc không hợp lệ bị từ chối thay vì được tự sinh, và đăng ký cùng một khóa công khai dưới hai validator ID bị từ chối. Thay đổi thành viên áp dụng từ một height tường minh và không ghi lại thành viên của các height trước đó. Khi storage được gắn với chain, PoF lưu bền các epoch thành viên kèm height hiệu lực, khóa công khai validator và hash block đã endorse theo từng height thông qua các phương thức state của ledger storage. Khi khởi động lại, node khôi phục đúng epoch và endorsed hash đã lưu thay vì dựng lại thành viên lịch sử từ môi trường hiện tại, nên validator thêm vào lúc phục hồi chỉ có hiệu lực từ height mới. Khi xóa validator, metadata khóa công khai của nó vẫn được giữ để các height lịch sử còn xác minh được, trong khi chỉ thành viên của epoch mới nhất là đang hoạt động. Nếu việc ghi state đồng thuận bền vững thất bại trong khi storage đã được gắn, việc endorse, thay đổi validator và finalize sẽ bị từ chối thay vì ghi nhận trong bộ nhớ.

Danh sách thành viên được lưu cùng ledger. Node từ chối khởi động khi các validator ID trong `HRC_POF_VALIDATORS` khác với thành viên đã lưu. Node có khóa ký không nằm trong danh sách sẽ ghi cảnh báo và không thể đề xuất hay bỏ phiếu.

Với `HRC_ENV=production`, việc khởi động cũng thất bại trừ khi cấu hình ít nhất ba validator, khóa ký của chính node khớp với một validator, mọi validator khác có `base_url` dùng HTTPS hoặc HTTP loopback, và mọi validator khác có credential truyền tải riêng hoặc qua `HRC_POF_TRANSPORT_TOKEN`. PoF cần ledger storage bền vững như mọi MainChain production.

## Yêu cầu của một federation

* **Số node**: quorum là `floor(2n/3)+1`. Bốn node vẫn chạy khi một node dừng. Ba node cần đủ cả ba, nên hãy dùng ít nhất bốn node nếu sự cố một máy không được làm dừng MainChain.
* **Đồng hồ**: lượt của leader tính theo đồng hồ. Đồng bộ mọi node bằng NTP.
* **Khóa tin cậy**: mọi node khai báo khóa ký block của tất cả thành viên trong map khóa block tin cậy.
* **Cùng phiên bản**: nâng cấp tất cả thành viên cùng lúc. Thành viên ở phiên bản trước không có các endpoint bỏ phiếu.

## Luân phiên leader và quorum

Thành viên được sắp xếp theo ID. Lượt đầu tiên của một height mở sau block trước 5 giây, và mỗi lượt kéo dài 10 giây (`view_seconds`). Leader là `members[(height + slot) % n]`, với `slot` là số thứ tự lượt, nên khi leader theo lịch không hoàn tất block trong lượt của mình, thành viên kế tiếp sẽ đề xuất. Trước block đầu tiên, lượt chỉ tính theo đồng hồ, nên các node thống nhất được lượt mà chưa cần chung block genesis. Lượt không có event đang chờ hoặc block dang dở thì không tạo gì.

Leader chốt một block theo các bước:

1. **Status**: hỏi block mới nhất của các node khác, và tải các block còn thiếu trước.
2. **Endorse**: thu endorsement đã ký cho block đề xuất từ đủ quorum. Endorsement của leader theo lịch đứng đầu trong block.
3. **Prepare**: thu đủ quorum phiếu cho block đã niêm phong.
4. **Commit**: gửi các phiếu prepare làm chứng nhận. Mỗi node lưu block ở trạng thái đã khóa trước khi trả phiếu commit.
5. **Append**: lưu block rồi gửi block kèm chứng nhận commit tới mọi node.

Node đã khóa một block chỉ bỏ phiếu cho block khác ở cùng height khi được đưa chứng nhận prepare của một lượt muộn hơn, và leader mới phải tiếp tục với block đã khóa ở lượt cao nhất mà nó tìm thấy. Vì vậy hai block khác nhau không thể cùng được chốt khi số node gian lận còn dưới một phần ba. Phiếu, khóa và chứng nhận commit mới nhất được lưu cùng ledger trước khi node trả lời, nên khởi động lại không làm mất chúng.

Mỗi leader chỉ được tính một endorsement cho mỗi height và lượt. Endorsement và phiếu không hợp lệ bị loại và không làm mất hiệu lực một quorum hợp lệ. Request giữa các node chạy song song mà không giữ khóa MainChain. URL peer dùng HTTP thường bị từ chối, trừ URL loopback.

## Proof đang chờ và bắt kịp dữ liệu

Mỗi node đưa đăng ký Sub-Chain và proof của chính nó lên MainChain khi tới lượt làm leader. Với `n` node, việc này có thể mất khoảng `n × 10` giây. Trong lúc đó `submit-proof` trả HTTP 202 không kèm `main_chain_block_index`, và proof vẫn nằm trong hàng đợi của node.

Node vừa ngoại tuyến sẽ tải các block còn thiếu từ node khác, kiểm tra từng block và chứng nhận commit của block mới nhất trước khi lưu. Khi các node chạy lần đầu, chúng dùng block genesis đã ký của leader hoàn tất block đầu tiên. Khi số node liên lạc được ít hơn quorum, không block nào được tạo, một cảnh báo được ghi log và event tiếp tục chờ.

## Thành viên gian lận

Với `n` node, tối đa `(n - 1) / 3` thành viên (làm tròn xuống) có thể nói dối hoặc ký các phiếu mâu thuẫn mà không làm MainChain tách nhánh: một trong bốn, hai trong bảy. Kiểm thử tự động chạy một thành viên như vậy trong bốn. Nó ký mọi phiếu được hỏi, chạy hai bản cùng một khóa, quên các phiếu cũ, giấu block đã khóa và gửi lịch sử giả.

* **Ngày giờ**: node không endorse block có timestamp vượt đồng hồ của nó quá một lượt (10 giây).
* **Lịch sử**: node kiểm tra từng trang block cùng endorsement trước khi hỏi trang kế tiếp.
* **Trả lời chậm**: node chờ một phản hồi tối đa 5 giây, đọc tối đa 16 MiB và giữ tối đa 8 request đang mở cho mỗi thành viên.

Thành viên gian lận vẫn có thể bỏ phí lượt leader của nó, đề xuất event bất kỳ qua được bước xác thực, và gửi nhiều request làm các node khác quá tải. Khi phát hiện, hãy bỏ transport token của nó và ngừng nhận kết nối từ nó.

## Xác thực block và finalize

Xác thực block kiểm tra liên kết previous-hash, tính liên tục của height, timestamp không vượt đồng hồ cục bộ quá 300 giây (`max_clock_drift_seconds`), số validator tối thiểu và chữ ký hợp lệ của leader theo lịch mà các endorsement khác không thể thay thế. Chữ ký creator PoA từ bước tạo cục bộ vẫn là một phần của block; endorsement PoF được thêm trên chữ ký đó. Việc ký endorsement và endorsement proposal cũng bị từ chối khi federation dưới số validator tối thiểu, và xác minh endorsement yêu cầu loại đồng thuận `proof_of_federation` trong chi tiết endorsement.

Chữ ký endorsement dùng định dạng thông điệp có phiên bản. Chữ ký định dạng cũ bị từ chối mặc định; chỉ đặt `HRC_POF_ALLOW_LEGACY_SIGNATURES=true` trong lúc chuyển đổi các block lịch sử.

## Chạy thử trên máy

```bash
python -m scripts.verify_pof_failover
```

Script chạy bốn server production trên `127.0.0.1` với dữ liệu tạm, dừng một leader, kiểm tra ba node còn lại vẫn chạy tiếp, bật lại node đó rồi so sánh bốn MainChain.

## Liên quan

* [Chia sẻ PoF](./pof.md)
* [Proof of Authority](./poa.md)
* [Cơ chế đồng thuận](../workflows/consensus_mechanisms.md)
* [Cấu hình](../reference/config.md)
