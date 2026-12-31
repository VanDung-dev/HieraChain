---
title: "Cấu hình"
description: "Biến môi trường và thiết lập trong hierachain/config/settings.py; cách override và giá trị mặc định."
icon: material/tune
---

# Cấu hình hệ thống

## Mục đích

Trang này liệt kê các thiết lập chính của HieraChain, giá trị mặc định và cách override. Mọi giá trị đều định nghĩa trong `hierachain/config/settings.py` và đọc từ biến môi trường hoặc hằng số.

## Phạm vi

* Áp dụng cho API, CLI và các thành phần Sub-Chain/Main Chain chạy trong cùng tiến trình Python.
* Không bao gồm phần triển khai hạ tầng như Kubernetes manifest hay reverse proxy. Chỉ bao gồm biến mà HieraChain đọc trực tiếp.

## Cách truy cập cấu hình trong mã

```python
from hierachain.config.settings import settings

print(settings.API_HOST, settings.API_PORT)
print(settings.CONSENSUS_TYPE)
print(settings.AUTH_ENABLED)
```

## Biến môi trường và mặc định

### Môi trường chạy

* `HRC_ENV` chọn lớp cấu hình; dùng `ENV` khi `HRC_ENV` không được đặt hoặc để trống. Nếu đặt cả hai, `HRC_ENV` được ưu tiên. Giá trị không phân biệt chữ hoa/thường và bỏ khoảng trắng hai đầu: `dev` / `development`, `test` / `testing` hoặc `production` / `prod` / `product` (mặc định development khi cả hai để trống). Giá trị khác sẽ gây lỗi thay vì chọn development.
* `.env` được nạp trước khi định nghĩa các thiết lập đọc biến môi trường. Đặt `HRC_ENV_FILE` để dùng tệp dotenv khác. Giá trị đã có trong môi trường tiến trình được ưu tiên hơn giá trị trong tệp.

### API

* `HRC_API_HOST` (mặc định: `localhost` ở dev, `127.0.0.1` ở production)
* `HRC_API_PORT` (mặc định: `2661`)
* `HRC_API_TIMEOUT_KEEP_ALIVE` (mặc định: `15` giây): thời gian giữ một kết nối nhàn rỗi.
* `HRC_API_LIMIT_CONCURRENCY` (mặc định: `500`): số kết nối đồng thời tối đa; kết nối vượt mức nhận HTTP 503.
* `HRC_API_SSL_CERTFILE`, `HRC_API_SSL_KEYFILE` (mặc định: rỗng): phục vụ HTTPS trực tiếp, ví dụ giữa các thành viên PoF trong mạng riêng. Endpoint công khai nên kết thúc TLS tại reverse proxy.
* `API_VERSION` (hằng số: `ledger`; các route business/admin có tiền tố riêng)

### Đồng thuận và blockchain

* `HRC_MAINCHAIN_CONSENSUS` (mặc định: `proof_of_authority`; đọc `HRC_CONSENSUS_TYPE` khi biến này không được đặt). `proof_of_federation` chỉ áp dụng cho MainChain và cho phép nhiều node cùng thống nhất chain này, ở mọi môi trường. [Lớp liên kết PoF trên PoA](../consensus/pof-linking.md)
* `HRC_FEDERATION_CHANNEL` (mặc định: rỗng). Đặt ID của channel lưu bền vững dành riêng cho bên phát hành để bật công bố và cấp quyền PoF. Luồng chia sẻ sử dụng các Sub-Chain PoA. [Thiết lập PoF](../consensus/pof.md)
* `HRC_POF_VALIDATORS` (chỉ liên kết PoF): đối tượng JSON lấy validator ID làm khóa; mỗi mục yêu cầu một `public_key` Ed25519 duy nhất dạng hex và có thể đặt `base_url` cùng trường `transport_token` tùy chọn riêng theo peer. Khóa công khai thiếu hoặc trùng bị từ chối. Production yêu cầu ít nhất ba thành viên và `base_url` cho từng thành viên khác. ID các thành viên được lưu cùng ledger, và node có danh sách khác sẽ từ chối khởi động. [Lớp liên kết PoF trên PoA](../consensus/pof-linking.md)
* `HRC_POF_TRANSPORT_TOKEN` (chỉ liên kết PoF): credential truyền tải dự phòng dùng khi mục validator không có `transport_token`; credential riêng theo peer chỉ có phạm vi cho mục leader của node nhận hoặc mục leader đang yêu cầu. URL peer dùng HTTP thường bị từ chối trừ loopback.
* `HRC_POF_TLS_CA_FILE` (chỉ liên kết PoF, tùy chọn): file chứng chỉ CA dùng để xác minh chứng chỉ HTTPS của các thành viên khác. Khi không đặt, dùng bộ CA mặc định.
* `HRC_POF_ALLOW_LEGACY_SIGNATURES` (mặc định: `false`). Khi là `true`, xác minh PoF chấp nhận chữ ký thô cũ trên block hash cho dữ liệu lịch sử và ghi log cảnh báo; chỉ dùng khi chuyển đổi, vì chữ ký endorsement có phiên bản là định dạng mặc định.
* `HRC_BLOCK_INTERVAL` (mặc định `0.0` giây) đặt giãn cách bổ sung cho PoA. Khi interval dương, bước xác minh yêu cầu ít nhất nửa khoảng giãn cách này. Ordering của Sub-Chain mặc định dùng `block_size=50` và `batch_timeout=1.0` giây.
* Gọi `HierarchyManager.configure_auto_proof_submission(enabled, interval=60.0)` để thay đổi việc gửi proof tự động khi đang chạy. `HRC_AUTO_PROOF_SUBMISSION` đặt trạng thái ban đầu.
* `HRC_VALIDATOR_IDENTITY`: đường dẫn tệp danh tính nút (mặc định: `validator_key.json`) gồm ID nút, ID MSP và khóa ký riêng/công khai. `hrc key generate --node-id <id>` ghi tệp này; đầu ra hai trường khi không có `--node-id` là chưa đủ. Xem [Khởi động nhanh](../getting-started/quickstart.md).
* `HRC_BLOCK_TRUSTED_KEYS_FILE`: file JSON bắt buộc ánh xạ `creator_id` tới public key Ed25519 dạng hex. Khóa ký block trong `HRC_VALIDATOR_IDENTITY` phải khớp mục tương ứng. Thiếu file hoặc khóa không khớp sẽ chặn chain/API khởi động. Mọi block, kể cả genesis, đều cần chữ ký tin cậy. Chain cũ có block không ký cần được di chuyển dữ liệu trước khi khởi động.
* Để xoay khóa ký block định kỳ, đặt cả `block_signing_key_id` và `block_signing_key` trong tệp danh tính. Trường sau chứa khóa riêng Ed25519 dạng hex. Thêm ID mới và khóa công khai tương ứng vào tệp trust trước khi xoay khóa. Giữ các khóa công khai của block lịch sử để xác thực toàn bộ khi khởi động. Block mới dùng ID đã cấu hình làm `creator_id`, còn node và federation giữ danh tính và khóa ký hiện có. Tệp thiếu cả hai trường tiếp tục dùng `node_id` và khóa ký hiện có cho block.

### Lưu trữ và cache

* `HRC_STORAGE_BACKEND` / `DATABASE_URL` / `HRC_DATABASE_URL` (mặc định: `postgres` ở development và production, `memory` ở test; giá trị được nhận diện: `sqlite`, `postgres` / `postgresql`, `redis`, `memory`). Backend không hợp lệ sẽ chặn API khởi động và khởi tạo chain storage. `HierarchyManager` và orderer Sub-Chain dùng `RedisLedgerAdapter` với `redis`, yêu cầu primary cho phép ghi, AOF khỏe, fsync mỗi lần ghi, không eviction và không nạp AOF bị cắt cụt; xem [điều kiện Redis ledger](../modules/storage.md#redis-ledger). Redis vẫn dùng được trong các adapter riêng cho indexing, trạng thái xác thực và rate limit.
* Trong production, khi backend được chọn là PostgreSQL, cần đặt rõ `DATABASE_URL` hoặc `HRC_DATABASE_URL`. API từ chối URL fallback local có sẵn khi khởi động; bước này không kiểm tra kết nối tới database.
* `DATABASE_URL` được ưu tiên khi có giá trị. Nếu rỗng hoặc chỉ có khoảng trắng, hệ thống dùng `HRC_DATABASE_URL`.
* Nếu PostgreSQL không khả dụng, khởi tạo storage của chain sẽ thất bại. Đặt `HRC_STORAGE_BACKEND=sqlite` để chọn SQLite tường minh.
  Khi không cấu hình URL cơ sở dữ liệu, MainChain dùng `hierachain.db` và orderer của mỗi Sub-Chain dùng `data/<chain>/hierachain.db`. Backend SQL được chọn và URL cơ sở dữ liệu phải khớp nhau khi cấu hình cả hai.
* Với `HRC_STORAGE_BACKEND=memory`, hierarchy giữ registry trong bộ nhớ và mỗi orderer dùng một SQLite trong bộ nhớ riêng để lưu block. Ordering journal vẫn dùng tệp cục bộ. Dùng backend ledger bền vững để phục hồi sau khi tiến trình khởi động lại.
* Cache theo instance: `AdvancedCache(max_size=10000, eviction_policy="lru")` nhận cấu hình riêng; `set(key, value, ttl=...)` đặt TTL cho entry. `KeyManager` dùng cache khóa/quyền riêng và `cache_ttl` (mặc định: `300` giây). `block_cache_size` của Ordering vẫn là key cấu hình service (mặc định: `100`), không phải thuộc tính `Settings`.
* `HRC_SNAPSHOT_INTERVAL_BLOCKS` (mặc định: `1000`): số block giữa hai snapshot projection có chữ ký của một Sub-Chain; `0` để tắt. Xem [Nạp lại trạng thái chuỗi](../workflows/chain-rehydration.md).
* `HRC_MIN_FREE_DISK_MB` (mặc định: `100`): `/api/ledger/ready` báo lỗi khi thư mục dữ liệu còn ít chỗ trống hơn mức này.
* DB: `DATABASE_URL` (fallback khi development: `postgresql://localhost:5432/hierachain`, không nhúng credential; không dựa vào fallback này trong production)
* Redis: `HRC_REDIS_HOST` hoặc `REDIS_HOST` (`localhost`), `HRC_REDIS_PORT` hoặc `REDIS_PORT` (`6379`), `REDIS_DB` (`0`). Tên có tiền tố HRC được ưu tiên.

### IPFS (lưu trữ off-chain)

* `HRC_IPFS_ENABLED` (mặc định: `false`). Bật hoặc tắt IPFS cho dữ liệu lớn.
* `HRC_IPFS_HOST` (mặc định: `/ip4/127.0.0.1/tcp/5001`). Địa chỉ daemon IPFS.
* `HRC_IPFS_TIMEOUT` (mặc định: `120` giây). Thời gian chờ tối đa cho thao tác IPFS.
* `HRC_IPFS_ENCRYPTION_KEY`: bắt buộc với factory IPFS từ môi trường, gồm đúng 64 ký tự hex (32 byte). Giá trị thiếu hoặc không hợp lệ gây `IPFSError`. Các nút đọc cùng đối tượng đã mã hóa cần cùng khóa, nonce và metadata AAD; phải giữ khóa qua các lần khởi động lại.

### Tài nguyên của ordering

* `HRC_EVENT_POOL_MAX_SIZE` (mặc định: `10000`) giới hạn hàng đợi event của ordering.

### Bảo mật và authentication

* Authentication: `HRC_AUTH_ENABLED` (mặc định `false` ở dev/test và bắt buộc `true` ở production; đặt tường minh thành `false` sẽ chặn production khởi động)
* `HRC_API_KEYS_FILE`: bắt buộc trong production và được nạp ở mọi môi trường khi `HRC_AUTH_ENABLED=true`; ngoài production, thiếu file chỉ ghi cảnh báo. Tạo key bằng `hrc key create-api-key`. Đường dẫn tới file JSON chứa key không rỗng, đọc được; mỗi key dài ít nhất 32 ký tự và có `user_id` cùng danh sách `permissions` không rỗng. Server đang chạy tự đọc lại file khi file thay đổi, nên key được thêm, sửa hoặc xóa có hiệu lực từ request kế tiếp. Nếu file sau khi sửa bị thiếu, không hợp lệ hoặc không còn key nào hoạt động, server ghi log lỗi và giữ các key trước đó.
* `HRC_API_KEY_REVOCATIONS_DB` (mặc định: `data/api_key_revocations.sqlite3`): lưu bền vững API key đã thu hồi và brute-force lockout cục bộ cho API production. Mọi worker trên một host phải dùng chung file ghi được và bền vững này.
* `HRC_AUTH_STATE_REDIS_URL` (tùy chọn): khi đặt, API key revocation, brute-force lockout, chống replay nonce của secure-event và rate limit verify-identity dùng cùng Redis giữa các host. Cần cấu hình Redis persistence nếu trạng thái này phải tồn tại sau khi Redis khởi động lại. Lỗi backend sẽ từ chối request thay vì dùng trạng thái cục bộ.
* `HRC_API_STATE_DB` (tùy chọn, mặc định: rỗng): khi đặt và `HRC_AUTH_STATE_REDIS_URL` rỗng, chống replay nonce của secure-event và rate limit verify-identity dùng file SQLite dùng chung này. Đây là lựa chọn nhiều worker trên một host; để rỗng sẽ dùng fallback bộ nhớ trong tiến trình.
  Profile Compose một writer đặt giá trị này thành `/app/data/api-state.sqlite3` trên volume của writer.
* `HRC_API_KEY_LOCATION` (`header`), `HRC_API_KEY_NAME` (`X-API-Key`)
* `HRC_PRIVATE_COLLECTION_KEY`: khóa bọc 32 byte dạng hex, bắt buộc cho private collection lưu bền vững. Giữ khóa ngoài cơ sở dữ liệu ledger và dùng chung cho các process mở cùng registry. Khi mở registry cũ, HieraChain tạo khóa collection mới và mã hóa lại các mục hiện có trước khi lưu registry đã chuyển đổi. Bản sao lưu trước khi chuyển đổi vẫn có thể chứa khóa cũ.
* Không có master-key provider: `HRC_MASTER_KEY_FILE` khác rỗng, hoặc `HRC_MASTER_KEY_SOURCE` khác `env`, khiến ứng dụng dừng khởi động với lỗi.
* Bảo vệ brute-force:
    * `HRC_BF_MAX_FAILURES` (mặc định: `5`)
    * `HRC_BF_LOCKOUT_SECONDS` (mặc định: `900` = 15 phút)
    * `HRC_BF_WINDOW_SECONDS` (mặc định: `300` = 5 phút)
    * TTL khóa của Redis tuân theo `HRC_BF_LOCKOUT_SECONDS`; mỗi yêu cầu kiểm tra khóa đều đọc khóa dùng chung. SQLite và Redis đếm số lần thất bại một cách nguyên tử giữa các worker. Redis dùng thời gian máy chủ và cập nhật Lua nguyên tử cho cửa sổ thất bại và ngưỡng khóa. Bộ đếm lần thử của memory/file vẫn thuộc riêng từng tiến trình.

### Định danh node

* `HRC_NODE_ID` (mặc định: `default-node`; `NODE_ID` là alias dự phòng). Tên có tiền tố HRC được ưu tiên.

### CORS

* `HRC_CORS_ALLOW_ALL` (`true` ở dev, `false` ở production)
* `HRC_CORS_ORIGINS` (danh sách CSV domain; production cần giá trị cụ thể)
* `CORS_ALLOW_METHODS` (danh sách method cho phép)
* `CORS_ALLOW_HEADERS` (danh sách header cho phép)

### HTTPS

HieraChain không thêm `Strict-Transport-Security`. Hãy cấu hình HSTS tại reverse proxy HTTPS.

### Rate limiting

* `HRC_RATE_LIMIT` (`false` ở dev/test; `true` ở production)
* `HRC_RATE_LIMIT_RPM` (mặc định: `100` requests/phút)
* `HRC_RATE_LIMIT_BACKEND` (mặc định: `memory`): `memory` đếm theo từng tiến trình; `redis` dùng chung bộ đếm giữa các tiến trình và node. Giới hạn áp dụng theo IP của client.
* Với backend `redis`, lỗi và timeout Redis từ chối request không thuộc diện miễn trừ bằng HTTP 503 (fail-closed). Kiểm tra Redis chạy ngoài event loop của API.
* Store replay/rate-limit của admin tách khỏi `HRC_RATE_LIMIT_BACKEND`: cấu hình `HRC_API_STATE_DB` hoặc `HRC_AUTH_STATE_REDIS_URL`. Nếu store đã cấu hình không khả dụng, secure-event và verify-identity trả HTTP 503 thay vì fallback về trạng thái cục bộ trong tiến trình.

### Monitoring và metrics

* `/metrics` luôn bật ở tầng ứng dụng (yêu cầu quyền admin) và xuất registry Prometheus mặc định cộng các gauge nghiệp vụ ledger.
* `HRC_TRUSTED_PROXIES` (mặc định: `127.0.0.1`). IP của reverse proxy tin cậy (cho HTTP/2, HTTP/3).

### Zero-knowledge (ZK)

Không có hệ thống zero-knowledge proof. `HRC_ENABLE_ZK_PROOFS=true` và `HRC_ZK_REQUIRED_MAINCHAIN=true` gây lỗi khi khởi động ở mọi môi trường; các biến `HRC_ZK_*` cũ khác bị bỏ qua.

### Đồng bộ trạng thái cross-level

* `HRC_CROSS_LEVEL_SYNC` (mặc định: `true`): neo proof của Sub-Chain lên MainChain của cùng node.
* `HRC_AUTO_PROOF_SUBMISSION` (mặc định `true`) cho phép Sub-Chain do `HierarchyManager` quản lý gửi proof đến hạn lên MainChain trong thời gian rảnh. Đặt `false` để chỉ gửi proof khi được yêu cầu.
* `HRC_PROOF_SUBMISSION_INTERVAL` (mặc định `60` giây) đặt khoảng cách tối thiểu giữa các lần tự gửi proof, đồng thời là chu kỳ đối chiếu sổ cái và neo sang nhân chứng. Dùng số nguyên dương. Block chỉ chứa xác nhận của anchor trước và metadata đồng thuận sẽ không kích hoạt thêm một anchor.
* `HRC_REMOTE_MAINCHAIN_URL` (mặc định rỗng): URL gốc của MainChain bên ngoài dùng làm nhân chứng. Khi được đặt, mọi Sub-Chain do manager quản lý sẽ tự động neo sang đó, độc lập với `HRC_AUTO_PROOF_SUBMISSION`. Dùng HTTPS khi đi ra ngoài mạng tin cậy. Xem [Nhân chứng tự động và đối chiếu](../modules/cluster.md).
* `HRC_REMOTE_MAINCHAIN_API_KEY` (mặc định rỗng): API key gửi tới nhân chứng; key cần quyền `proofs`.
* `HRC_2PC_TTL_SECONDS` (mặc định: `86400`): thời gian giữ giao dịch cross-chain đã kết thúc trong bộ nhớ coordinator. Giao dịch chưa kết thúc hoặc đang được claim không bao giờ bị xóa; `0` tắt pruning.

### Tích hợp

Ứng dụng quản lý đồng bộ ERP và gửi event nghiệp vụ qua REST hoặc SDK. Xem [tích hợp Web2](../how-to/integrate-web2.md).

### Logging

* `LOG_LEVEL`: lớp môi trường được chọn cố định thuộc tính này ở `DEBUG` trong dev/test và `WARNING` trong production. Đặt biến môi trường `LOG_LEVEL` không ghi đè các giá trị của lớp.
* `HRC_LOG_FORMAT`: `text` (mặc định) hoặc `json` (cho log tập trung như ELK/Loki).
* `HRC_LOG_FILE` (mặc định: rỗng): ghi thêm log vào file xoay vòng này (10 MB mỗi file, giữ năm file cũ). Trong container, thiết lập này bị bỏ qua; log đi ra standard output.
* `HRC_LOG_SQL_DETAIL` (mặc định: `false`)

Các lệnh khởi động cấu hình Uvicorn riêng: `python -m hierachain` chọn `debug` khi settings có mức DEBUG và `info` trong các trường hợp còn lại; `hrc node start` dùng `info`. `HRC_LOG_FORMAT` điều khiển formatter của ứng dụng.

### CLI

* `CLI_CONFIG_FILE` (mặc định: `data/config.yaml`; cấu hình node mặc định cho `hrc --config`)

## Ví dụ .env (development)

Thêm identity ký và bản đồ trusted key theo [Bắt đầu nhanh](../getting-started/quickstart.md) trước khi khởi tạo chain.

```dotenv
HRC_ENV=dev
HRC_API_HOST=0.0.0.0
HRC_API_PORT=2661
HRC_MAINCHAIN_CONSENSUS=proof_of_authority
HRC_AUTH_ENABLED=false
HRC_CORS_ALLOW_ALL=true
DATABASE_URL=postgresql://localhost:5432/hierachain
```

## Cấu hình production khuyến nghị (tối thiểu)

```dotenv
HRC_ENV=production
HRC_API_KEYS_FILE=/run/secrets/api_keys.json
HRC_VALIDATOR_IDENTITY=/run/secrets/identity.json
HRC_BLOCK_TRUSTED_KEYS_FILE=/run/secrets/trusted_block_keys.json
HRC_API_KEY_REVOCATIONS_DB=/var/lib/hierachain/api_key_revocations.sqlite3
HRC_NODE_ID=node1
HRC_API_HOST=0.0.0.0
HRC_AUTH_ENABLED=true
HRC_CORS_ALLOW_ALL=false
HRC_CORS_ORIGINS=https://portal.example.com
HRC_RATE_LIMIT=true
DATABASE_URL=postgresql://user:pass@db:5432/hierachain
HRC_STORAGE_BACKEND=postgres
HRC_IPFS_ENABLED=true
HRC_IPFS_HOST=/ip4/ipfs/tcp/5001
HRC_IPFS_ENCRYPTION_KEY=your_32_byte_hex_key_here
```
