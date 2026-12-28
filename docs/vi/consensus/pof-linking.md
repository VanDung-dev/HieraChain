---
title: "Lớp liên kết PoF trên PoA"
description: "Lớp liên kết PoF trên các node PoA: leader luân phiên theo height và endorsement quorum trên các block cục bộ đã ký bằng PoA."
---

# Lớp liên kết PoF trên PoA

PoA là cơ chế đồng thuận nội bộ chính của từng node và chain: PoA đảm nhiệm việc tạo và sắp xếp block cục bộ, cùng việc ký của creator theo danh tính authority riêng của node. Mỗi node leader giữ ledger cục bộ đã ký bằng PoA của riêng mình.

PoF là lớp liên kết nằm trên các node PoA đó. PoF nối các node PoA với nhau qua leader luân phiên theo height của block và các endorsement quorum từ các node leader. Endorsement PoF là bổ sung cho chữ ký creator PoA trên block, không bao giờ thay thế chữ ký đó.

PoF cũng có thể được chọn làm loại đồng thuận riêng của chain qua selector `proof_of_federation` trong môi trường phát triển và kiểm thử. Việc tạo block bằng PoF còn là thử nghiệm: hụt quorum, không có block mới quá một giờ, hoặc một node bỏ lỡ block đều có thể làm chain dừng cho tới khi người vận hành can thiệp. Với `HRC_ENV=production`, API từ chối khởi động và MainChain hoặc Sub-Chain từ chối khởi tạo với selector này; hãy dùng `proof_of_authority` cùng [nhân chứng bên ngoài](../modules/cluster.md).

[Luồng chia sẻ PoF](./pof.md) là một ứng dụng nghiệp vụ riêng: bên phát hành công bố một phiên bản từ Sub-Chain PoA và cấp quyền truy cập có thời hạn qua channel bền vững của bên phát hành được bật bằng `HRC_FEDERATION_CHANNEL`. Chia sẻ quyết định ai được dùng phiên bản đã công bố; lớp liên kết PoF endorse block giữa các node.

## Cấu hình selector

* Đồng thuận MainChain được chọn bằng `HRC_MAINCHAIN_CONSENSUS`, dùng dự phòng `HRC_CONSENSUS_TYPE`. Đặt một trong hai biến thành `proof_of_federation` sẽ chọn PoF làm loại đồng thuận riêng của chain.
* Sub-Chain chọn cùng loại đồng thuận theo từng chain bằng `config={"consensus_type": "proof_of_federation"}` trong cấu hình Python của nó.
* `proof_of_authority` vẫn là đồng thuận nội bộ mặc định khi không biến nào chọn PoF. Endpoint endorsement nội bộ được đăng ký ở mọi môi trường và đóng ngay với HTTP 503 cho tới khi cấu hình credential truyền tải.

## Cấu hình validator

Các node leader được cấu hình qua biến môi trường `HRC_POF_VALIDATORS` dưới dạng đối tượng JSON lấy validator ID làm khóa. Mỗi mục yêu cầu một `public_key` Ed25519 hợp lệ dạng hex và có thể đặt `base_url`. Mục cũng có thể đặt trường `transport_token` tùy chọn riêng cho từng peer; khi mục không có trường này, biến môi trường `HRC_POF_TRANSPORT_TOKEN` được dùng làm credential truyền tải dự phòng. Ở node nhận, credential riêng theo peer chỉ được chấp nhận cho mục leader của chính node đó hoặc mục leader đang yêu cầu, nên credential của một validator không thể xác thực request cho validator khác.

```dotenv
HRC_POF_VALIDATORS={"node_a":{"public_key":"<khóa công khai Ed25519 dạng hex>","base_url":"https://node-a.example.com","transport_token":"<credential riêng theo peer>"},"node_b":{"public_key":"<khóa công khai Ed25519 dạng hex>","base_url":"https://node-b.example.com"}}
HRC_POF_TRANSPORT_TOKEN=<credential truyền tải dự phòng>
```

Khóa công khai của validator là bắt buộc và duy nhất trong federation: khóa thiếu hoặc không hợp lệ bị từ chối thay vì được tự sinh, và đăng ký cùng một khóa công khai dưới hai validator ID bị từ chối. Thay đổi thành viên áp dụng từ một height tường minh và không ghi lại thành viên của các height trước đó. Khi storage được gắn với chain, PoF lưu bền các epoch thành viên kèm height hiệu lực, khóa công khai validator và hash block đã endorse theo từng height thông qua các phương thức state của ledger storage. Khi khởi động lại, node khôi phục đúng epoch và endorsed hash đã lưu thay vì dựng lại thành viên lịch sử từ môi trường hiện tại, nên validator thêm vào lúc phục hồi chỉ có hiệu lực từ height mới. Khi xóa validator, metadata khóa công khai của nó vẫn được giữ để các height lịch sử còn xác minh được, trong khi chỉ thành viên của epoch mới nhất là đang hoạt động. Nếu việc ghi state đồng thuận bền vững thất bại trong khi storage đã được gắn, việc endorse, thay đổi validator và finalize sẽ bị từ chối thay vì ghi nhận trong bộ nhớ.

Runtime production từ chối PoF trước khi tới bước cấu hình này. Để bảo vệ thêm một lớp, `build_configured_pof()` với settings production cũng báo lỗi trừ khi cấu hình ít nhất ba validator, khóa ký của chính node khớp với một validator đã cấu hình, mọi URL peer đều là HTTPS hoặc HTTP loopback, và mọi peer có URL đều có credential truyền tải riêng theo validator hoặc qua `HRC_POF_TRANSPORT_TOKEN`.

## Luân phiên leader và quorum

Leader của một height được chọn từ thành viên có hiệu lực tại height đó, theo vòng luân phiên validator đã sắp xếp. Endorsement của leader tại height đó đến trước. Quorum hợp lệ cần `floor(2n/3)+1` endorsement hợp lệ khác nhau từ các node leader trên epoch thành viên của height đó, với một endorsement cho mỗi leader tại một height, và endorsement của chính leader theo lịch tại height đó phải hợp lệ. Một endorsement không hợp lệ từ node không phải leader không làm mất hiệu lực một quorum hợp lệ khác; endorsement giả bị loại trong lúc thu thập, và bước lắp ráp block xác minh lại từng endorsement (thành viên leader, loại đồng thuận, round, block hash và chữ ký) trước khi đưa vào. `verify_quorum_signatures()` nhận `block_index` để kiểm tra quorum mức thông điệp theo epoch thành viên của height đó thay vì tập validator hiện tại. Endorsement thứ hai cho một block khác ở cùng height bị từ chối, tức leader không thể endorse hai block khác nhau tại một height. Endorsement được thu thập song song từ các peer mà không giữ khóa chain của MainChain. URL peer dùng HTTP thường bị từ chối, trừ URL loopback.

## Xác thực block và finalize

Xác thực block kiểm tra liên kết previous-hash, tính liên tục của height, khoảng cách tối đa giữa các timestamp của block (mặc định 3600 giây), số validator tối thiểu và chữ ký hợp lệ của leader theo lịch mà các endorsement khác không thể thay thế. Chữ ký creator PoA từ bước tạo cục bộ vẫn là một phần của block; endorsement PoF được thêm trên chữ ký đó. Việc finalize block thiếu đường leader/khóa/quorum hợp lệ sẽ gây lỗi thay vì âm thầm tạo block thiếu đường endorsement bắt buộc. MainChain coi việc PoF finalize bị từ chối là block chưa được finalize và giữ pending event để thử lại sau, còn SubChain từ chối block đã xếp thứ tự và không lưu nó vào storage. Luân phiên leader vẫn tất định: nếu leader theo lịch của một height không khả dụng, height đó không tự động bị bỏ qua, các node báo lỗi rõ ràng và chờ leader đó thay vì phân kỳ theo lịch khác. Việc ký endorsement và endorsement proposal cũng bị từ chối khi federation dưới số validator tối thiểu, và xác minh endorsement yêu cầu loại đồng thuận `proof_of_federation` trong chi tiết endorsement.

Chữ ký endorsement dùng định dạng thông điệp có phiên bản. Chữ ký định dạng cũ bị từ chối mặc định; chỉ đặt `HRC_POF_ALLOW_LEGACY_SIGNATURES=true` trong lúc chuyển đổi các block lịch sử.

## Liên quan

* [Chia sẻ PoF](./pof.md)
* [Proof of Authority](./poa.md)
* [Cơ chế đồng thuận](../workflows/consensus_mechanisms.md)
* [Cấu hình](../reference/config.md)
