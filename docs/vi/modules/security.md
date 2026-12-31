---
title: "Module bảo mật"
description: "Tổng quan về hệ thống bảo mật đa tầng: xác thực API, quản lý khóa, làm sạch input và toàn vẹn ledger."
icon: material/shield-lock
---

# Module bảo mật (`hierachain/security/*`)

## Tổng quan

Module bảo mật cung cấp xác thực API key, quản lý khóa, sanitization và kiểm tra ledger có chữ ký. Kiểm tra scope HTTP và lời gọi Python trực tiếp có các luồng thực thi riêng.

## Năm nhóm bảo mật

Thiết kế gom các biện pháp bảo vệ thành năm nhóm phối hợp với nhau:

<div class="grid cards" markdown>

*   :material-account-lock:{ .lg .middle } __Phân quyền và truy cập__

    ---

    Xác thực API key và kiểm tra quyền theo route.
    [:octicons-arrow-right-24: Chi tiết](../security/authorization-access-control.md)

*   :material-lock-alert:{ .lg .middle } __Ghi nhật ký an toàn__

    ---

    Log JSON có cấu trúc, sanitization và che trường nhạy cảm.
    [:octicons-arrow-right-24: Chi tiết](../security/lockdown-logging.md)

*   :material-shield-check:{ .lg .middle } __Toàn vẹn và bảo vệ tài nguyên__

    ---

    Giới hạn tài nguyên tại API và ordering, cùng xác minh block có chữ ký khi nạp và commit ledger.
    [:octicons-arrow-right-24: Chi tiết](../security/fault-tolerance-integrity.md)

*   :material-security-network:{ .lg .middle } __Làm sạch input__

    ---

    Xác thực và làm sạch input để chặn injection.
    [:octicons-arrow-right-24: Chi tiết](../security/risk-analyzer.md)

*   :material-key-chain:{ .lg .middle } __Mã hóa và khóa__

    ---

    Provider khóa Ed25519, nạp node identity và mã hóa AES-GCM cho IPFS.
    [:octicons-arrow-right-24: Chi tiết](../security/encryption-keys.md)

</div>

## Cách các lớp kết nối

Runtime áp dụng các kiểm tra sau ở từng luồng tương ứng:

* API giới hạn kích thước và tần suất request, còn mỗi ordering service giới hạn số event đang chờ. Không có giới hạn CPU hay bộ nhớ; hãy đặt khi triển khai.
* Block có chữ ký được kiểm tra bằng khóa creator do operator phê duyệt; kiểm tra thông điệp đồng thuận phụ thuộc vào thành phần được chọn.
* Upload IPFS mặc định mã hóa. Kho ledger SQL không tự mã hóa mọi chi tiết sự kiện được lưu; hãy cấu hình mã hóa lưu trữ và kiểm soát truy cập tại môi trường triển khai.

## Cấu hình bảo mật

Các thiết lập chính nằm ở `hierachain/config/settings.py`:

* `AUTH_ENABLED` bật hoặc tắt xác thực API.

## Liên quan

*   [Kiến trúc bảo mật (Architecture)](../architecture/security.md)
*   [Neo proof từ xa](../workflows/proof-anchoring.md)

## Che bí mật theo field trong structured log

`sanitize_for_log()`, mọi mức của `SecureLogger`, context security event, details audit và `log_user_action()` che toàn bộ giá trị có tên field nhạy cảm trước khi duyệt dictionary và list. Các tên được hỗ trợ gồm API key, password, private key, credentials, token, session ID, authorization và field secret có tiền tố, dưới dạng snake_case, kebab-case hoặc camelCase. Container dưới field nhạy cảm trở thành `***`; public key thông thường vẫn hiển thị. Cơ chế chống log injection và che mẫu bí mật trong chuỗi vẫn áp dụng. Ứng dụng nên truyền bí mật trong field có tên; chuỗi không có tên bất kỳ không thể được nhận diện nhạy cảm một cách tin cậy.
