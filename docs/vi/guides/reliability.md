---
title: "Hướng dẫn độ tin cậy"
description: "Mẫu hình tăng độ tin cậy: journal, rollback, recovery, retry/idempotency, đồng bộ liên tầng."
icon: material/check-decagram
---

# Hướng dẫn độ tin cậy

## Mục đích

Đưa ra các thực hành để đảm bảo hệ thống vận hành ổn định, dễ hồi phục khi gặp sự cố.

## Thành phần liên quan

* Journal/Recovery: `hierachain/journal/journal.py`, `hierachain/consensus/ordering/recovery.py`
* Cross-level Sync: `HRC_CROSS_LEVEL_SYNC` qua `hierachain/hierarchical/hierarchy_manager/base.py`, `hierachain/cluster/cross_level_sync.py`

## Mẫu hình

* Nhật ký bền vững (Journal): ghi trước khi áp dụng thay đổi.
* Phục hồi vận hành: `hrc node backup` sao chép node đã dừng; bản sao ở nơi khác, backup PostgreSQL/Redis và thay thế node do deployment sở hữu. Xem [Độ bền dữ liệu và phục hồi sau sự cố](../how-to/disaster-recovery.md).
* Idempotency + Retry with backoff: lặp lại hành động mà không gây nhân đôi hiệu ứng.
* Watchdog ordering: service tự restart processor dừng bất thường với backoff và báo `MAINTENANCE`/`ERROR`; xem [Ordering](../consensus/ordering.md).

## Khuyến nghị triển khai

* Áp dụng journal cho thao tác thay đổi trạng thái quan trọng.
* Đặt ngưỡng, thời gian chờ hợp lý cho retry; đảm bảo idempotency key.
* Dùng metrics/alert để phát hiện vòng lặp retry bất thường.
