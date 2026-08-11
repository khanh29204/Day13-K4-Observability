# Báo cáo Day 13 Observability

## 1. Thông tin nhóm

- Tên nhóm: K4 - Raumanian
- Repository URL:
- Commit SHA cuối:
- Thành viên và vai trò:
  - Trương Quang Minh - 2A202601212 - Metrics/Traces
  - Phạm Ngọc Quốc Khánh - 2A202601254 - Logging & Middleware
  - Phạm Anh Minh - 2A202601260 - Security & Compliance
  - Phạm Hà Anh - 2A202601240 - Documentation & Evidence

## 2. Kết quả kỹ thuật

- Điểm `validate_logs.py`:
- Tổng số traces: 54 (Langfuse project "My Project", org "Pham's Organization")
- Số PII leak còn lại:
- Link/đường dẫn dashboard: `http://127.0.0.1:8000/dashboard` (FastAPI route, xem `app/dashboard.py`; nguồn dữ liệu `data/logs.jsonl`, 6 panel theo `config/dashboard.yaml`)

## 3. Logging và tracing

- Evidence correlation ID:
- Evidence PII redaction:
- Evidence trace waterfall:
- Giải thích một span đáng chú ý:

## 4. Prompt versioning

- Prompt name: `day13-chat`
- Version/label baseline: version 1, label `baseline` (cũng là `production` ban đầu)
- Version/label candidate: version 2, label `candidate` (thêm chỉ dẫn rút gọn câu trả lời còn tối đa 3 câu)
- Trace ID của mỗi version:
  - `label=baseline` → version 1 → trace `93d3882d1d643fe956b481c66c3064dd`
  - `label=candidate` → version 2 → trace `478e15435ba5acd87c2977c798b56fde`
- Bằng chứng đổi label hoặc rollback:
  - Đổi `production` sang version 2 → trace `9d29a52646c0f4084d7721fa5657c1b1` (metadata `prompt_version=2`, `prompt_label=production`)
  - Rollback `production` về version 1 → trace `10b958681090f872cd5b128c8910bb95` (metadata `prompt_version=1`, `prompt_label=production`)
  - Toàn bộ traces xem tại `https://cloud.langfuse.com/project/cmsod9yde02aead0jnsvww73p/traces/<trace_id>`; danh sách version tại Langfuse UI → Prompts → `day13-chat`

## 5. Dashboard, SLO và alerts

- Kết quả `validate_dashboard.py`: `HỢP LỆ: 6/6 panel có trong dashboard contract.`
- Evidence dashboard: screenshot của `http://127.0.0.1:8000/dashboard` sau khi chạy `python scripts/load_test.py --concurrency 5` (baseline 70+ request trong 60 phút) — lưu vào `submission/evidence/`
- SLO đã chọn và lý do: giữ nguyên contract mặc định trong `config/slo.yaml` và `config/dashboard.yaml` — latency P95 ≤ 3000ms, error rate ≤ 2%, cost ≤ $2.5/cửa sổ, tokens ≤ 50000, quality mean ≥ 0.75, traffic ≥ 1 request/phút. Đây là ngưỡng hợp lý cho một lab demo (không phải production thật) để dễ phát hiện lệch khi có incident.
- Alert rules và runbook: xem `config/alert_rules.yaml` / `docs/alerts.md`

## 6. Điều tra challenge

- Challenge ID: `day13-k4-observability-v1` (incident: `rag_slow`, threshold: 2000ms, cohort K4, seed 1304)
- Triệu chứng từ metrics: `GET /metrics` trước khi bật incident: `latency_p95 = latency_p99 = 1106ms` (traffic=10). Sau khi bật `rag_slow` và chạy `python scripts/load_test.py --challenge --concurrency 5`: `latency_p95 = latency_p99 = 2688ms` (traffic=15) — vượt ngưỡng `latency_threshold_ms=2000` trong `config/challenge.json`. Ở tầng client, `load_test.py` đo được latency thực tế 10.7s–13.5s cho 5 request (dù gửi với `--concurrency 5`), lớn hơn nhiều so với latency nội bộ ~2.6-2.7s ghi trong log — dấu hiệu nghẽn hàng đợi chứ không chỉ một request đơn lẻ chậm.
- Trace ID liên quan (Langfuse, lấy qua `/api/public/traces`):
  - session `k4-challenge-s01` → trace `1fc962ce810d8f94564e0d7604dcdd2c`, tổng 2.669s. Waterfall: span `retrieve` = 2.509s (94% tổng thời gian), span `generate` (LLM) chỉ 0.156s → khoanh vùng chính xác vào bước retrieval.
  - session `k4-challenge-s02` → trace `2cbd81c3a7eca9116acf18149bf0ed72` (2.665s)
  - session `k4-challenge-s03` → trace `8649f008226ac691c5d2aebacf8d899c` (2.667s)
  - session `k4-challenge-s04` → trace `d61ab8b9ca418de8b07b58b0a2b0794c` (2.665s)
  - session `k4-challenge-s05` → trace `1023eed382a96a0391e887268622a87d` (2.694s)
- Log line/correlation ID liên quan (`data/logs.jsonl`):
  - `{"event":"incident_enabled","payload":{"name":"rag_slow"},"ts":"2026-08-11T09:11:37.310563Z"}`
  - `correlation_id=req-bd17ed3b` (session `k4-challenge-s01`): `request_received` lúc `09:12:03.487084Z` → `response_sent` lúc `09:12:06.158705Z`, `latency_ms=2668` — khớp với trace `1fc962ce810d8f94564e0d7604dcdd2c` ở trên.
  - Bằng chứng nghẽn hàng đợi: 5 request gửi đồng thời nhưng `request_received` của chúng cách nhau đều đặn ~2.7s (`09:11:58.088`, `09:12:00.814`, `09:12:03.487`, `09:12:06.162`, `09:12:08.831`) thay vì gần như cùng lúc — server xử lý tuần tự chứ không song song.
- Root cause: `mock_rag.retrieve()` gọi `time.sleep(2.5)` (blocking, đồng bộ) khi `rag_slow` bật ([app/mock_rag.py:19-20](app/mock_rag.py#L19-L20)), được gọi từ trong `LabAgent.run` — chạy trên event loop của FastAPI (`async def chat` ở [app/main.py:52](app/main.py#L52)) mà không được đưa ra thread pool (`asyncio.to_thread`/`run_in_executor`). Một lời gọi `sleep` đồng bộ bên trong async handler sẽ chặn toàn bộ event loop, nên nhiều request đến cùng lúc không thể xử lý song song mà bị xếp hàng và chạy tuần tự — biến một độ trễ 2.5s ở một dependency thành tail latency tới ~13.5s cho request thứ 5 trong 5 request đồng thời.
- Fix action: đổi `time.sleep(2.5)` thành `await asyncio.sleep(2.5)`, hoặc bọc lệnh gọi retrieval thật (I/O-bound) bằng `asyncio.to_thread(...)`/executor để không chặn event loop; với vector store thật, thêm timeout + circuit breaker quanh lời gọi retrieval.
- Preventive measure: thêm alert riêng cho span-level p95 của `retrieve` (không chỉ latency tổng của request), thêm load test đồng thời (concurrency > 1) vào CI để bắt lỗi block-event-loop dạng này sớm, và bổ sung mục "có blocking call ẩn trong async path không?" vào checklist review code cho mọi I/O đồng bộ mới thêm vào request path.

## 7. Đóng góp cá nhân

Với mỗi thành viên, ghi rõ nhiệm vụ và link commit/PR tương ứng.

| Thành viên | Phần việc | Commit/PR | Điều đã học |
|---|---|---|---|
| Trương Quang Minh | Metrics/Traces | | Hiểu rõ cách dùng metrics và traces để xác định nguyên nhân sự cố. |
| Phạm Ngọc Quốc Khánh | Logging & Middleware | | Nắm được vai trò của logging và middleware trong việc theo dõi request. |
| Phạm Anh Minh | Security & Compliance | | Rèn luyện kỹ năng kiểm tra bảo mật và tuân thủ dữ liệu. |
| Phạm Hà Anh | Documentation & Evidence; Dashboard validation / evidence verification | | Làm quen với việc tổng hợp evidence và trình bày kết quả một cách rõ ràng. |
