---
title: Quy chuẩn ghi và phục hồi ledger
description: Định danh event, xác nhận bền vững, chứng thực, đối chiếu và phục hồi trong HieraChain.
---

# Quy chuẩn ghi và phục hồi ledger

## 1. Định danh và tiếp nhận

- Một event được định danh bằng phạm vi và `event_id`. Phạm vi là một Sub-Chain hoặc một Channel. Các phạm vi khác nhau có thể dùng cùng ID độc lập.
- Trong cùng phạm vi, gửi lại cùng ID và nội dung chuẩn hóa sẽ tham chiếu event gốc. Dùng lại ID với nội dung khác trả HTTP 409. Khi gửi lại Sub-Chain, giữ `event_id` và `timestamp` gốc. Channel gán thời gian ghi và đối chiếu nội dung đã ký ban đầu nếu có.
- Kiểm tra dữ liệu sẽ lưu trước khi xác nhận event mới. `event_type` tối đa 100 ký tự. `event_id`, `entity_id` và định danh người gửi được lưu tối đa 255 ký tự. Chuỗi trong event phải là UTF-8 hợp lệ và không chứa ký tự null. Giới hạn áp dụng sau chuẩn hóa và dùng chung cho các lượt ghi mới trên SQLite và Redis.
- Kiểm tra quyền và chữ ký yêu cầu ở đầu vào. Ordering giữ dữ liệu đã ký và xác minh lại khi chứng thực và replay trong các luồng có chữ ký tương ứng.

## 2. Xác nhận bền vững và trạng thái cuối

| Giai đoạn | Sub-Chain | Channel có storage bền vững |
| --- | --- | --- |
| Đã tiếp nhận | Event đã được `fsync` vào journal của ordering. | Bản ghi event đã được lưu vào journal của Channel. |
| Trung gian | `pending`, `processing` hoặc `certified`. | `pending`. |
| `ordered` | Block đã ký chứa event đã được lưu. | Block đã ký đã được ghi vào journal của Channel. |
| `rejected` | Quyết định từ chối đã được ghi vào journal từ chối. | Lỗi dữ liệu hoặc quyền được trả trước khi xác nhận tiếp nhận. |

Dùng `event_id` được trả về để tra đúng phạm vi qua [API ledger](../modules/api.md). Phản hồi gửi thành công hoặc thông báo event xác nhận hệ thống đã tiếp nhận. Tra đến trạng thái cuối nếu nghiệp vụ tiếp theo phụ thuộc vào việc block đã được lưu bền vững. Khi gặp HTTP 503, giữ lại ID và yêu cầu gốc để gửi lại. Phản hồi backpressure của Sub-Chain có `journaled` khi orderer xác định được event đã được lưu bền vững hay chưa.

## 3. Xác thực và đối chiếu

- Khi phục hồi Sub-Chain, xác minh lịch sử block đã ký và liền mạch, rồi replay các bản ghi journal còn chờ theo thứ tự. Tiếp nhận, tra cứu và replay tra event đã lưu trong cùng Sub-Chain. Kiểm tra timestamp khi phục hồi dùng thời điểm tiếp nhận ban đầu.
- Replay chỉ bỏ qua event đã lưu khi nội dung canonical khớp với bản ghi journal. Nếu khác nhau, orderer giữ chế độ bảo trì để người vận hành đối chiếu journal với lịch sử đã ký.
- Trên PostgreSQL, event từ journal cũ có dữ liệu vượt khả năng lưu nhận quyết định từ chối bền vững để các event hợp lệ tiếp tục được xử lý. Lỗi do database hoặc journal tạm thời không khả dụng đi qua luồng phục hồi. Block đã commit giữ nguyên hash và payload.
- Gửi proof và đọc lại từ storage dùng cùng một tip của Sub-Chain. Biên nhận proof chỉ ra proof đã lưu và index block trên MainChain và Sub-Chain nếu có. Trong báo cáo nhất quán, `tip_anchored` cho biết tip khớp chính xác. `consistent` cũng tính trường hợp anchor hợp lệ và các block phía sau chỉ chứa xác nhận cùng metadata đồng thuận.
- Gửi proof thủ công và tự động áp dụng chung quy tắc anchor trên MainChain. Event xác nhận ở Sub-Chain có timestamp tiếp nhận riêng. Nếu việc ghi gián đoạn, writer có thể khôi phục event xác nhận từ proof đã xác minh trên MainChain.
- Quyết định `COMMIT` liên chuỗi đã lưu bền vững được hoàn tất bằng cách thử lại các phía khi chúng phục hồi. Coordinator thử lại các quyết định còn dở trong thời gian hoạt động. Khi tắt, coordinator dừng worker trước khi giải phóng tài nguyên của các phía và journal.

## 4. Nâng cấp và kiểm chứng

Dừng writer trước khi đổi phiên bản và sao lưu database cùng volume journal. Thay đổi schema bổ sung index tra theo phạm vi. Event và block đã ký hiện có tiếp tục đọc được. Phiên bản cũ truy vấn theo ID toàn cục, vì vậy khi cần quay lui sau khi đã tái sử dụng ID giữa nhiều phạm vi, hãy dùng bản sao lưu tương thích.

Kiểm tra mỗi phạm vi dùng được cùng ID độc lập, gửi lại trong một phạm vi vẫn an toàn sau restart, và event không hợp lệ không làm kẹt event hợp lệ phía sau. Đối chiếu biên nhận proof với MainChain. Kiểm chứng phục hồi liên chuỗi khi một phía tạm thời gián đoạn rồi hoạt động trở lại.
