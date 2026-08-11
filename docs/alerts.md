# Template Alert và Runbook

Mỗi alert phải dựa trên triệu chứng người dùng hoặc SLO, không dựa trực tiếp vào tên implementation nội bộ.

## Alert 1

- Tên: `high-latency-p95`
- Severity: Critical (P1)
- SLI/SLO liên quan: `latency_p95_ms` — objective ≤ 3000ms, target 99.5% (`config/slo.yaml`); panel `latency` trong `config/dashboard.yaml` có threshold `p95 lte 3000`.
- Điều kiện và thời gian duy trì: `latency_p95` (từ `GET /metrics` hoặc panel Latency) > 3000ms, duy trì liên tục ≥ 5 phút (≥ 3 lần đo ở refresh 30s–1 phút).
- Ảnh hưởng tới người dùng: chat trả lời chậm hoặc timeout ở phía client; ảnh hưởng mọi feature vì latency đo ở toàn bộ `/chat`. Đã quan sát thực tế: khi bật `rag_slow`, latency nội bộ mỗi request ~2.6-2.7s nhưng khi có nhiều request đồng thời, latency phía client bị đẩy lên 10.7–13.5s do request bị xếp hàng (event loop bị chặn bởi `time.sleep()` đồng bộ trong `retrieve()`).
- Ba bước kiểm tra đầu tiên:
  1. Xem panel Latency và panel Traffic cùng lúc — xác nhận p95/p99 thật sự vượt ngưỡng và không phải do traffic tăng đột biến đơn thuần.
  2. Mở Langfuse → Traces, sort theo Latency giảm dần trong đúng khung thời gian alert, mở trace chậm nhất, xem waterfall để biết span nào chiếm phần lớn thời gian (ví dụ `retrieve` so với `generate`).
  3. Lấy `correlation_id`/`session_id` của trace đó, tra trong `data/logs.jsonl` các dòng `request_received`/`response_sent` liên quan và dòng `incident_enabled` gần nhất để xác nhận nguyên nhân (incident test đang bật, dependency chậm thật, hay nghẽn do tải đồng thời).
- Mitigation tạm thời: nếu do incident test → tắt ngay bằng `POST /incidents/rag_slow/disable`; nếu do nghẽn event loop dưới tải đồng thời → tạm giảm concurrency phía client hoặc chạy `uvicorn` với nhiều worker; nếu dependency thật sự chậm → bật timeout/fallback trả lời rút gọn cho bước retrieval.
- Owner: role "Dashboard, SLO & Alert" (theo phân vai trong `README.md`).

## Alert 2

- Tên: `elevated-error-rate`
- Severity: Critical (P1)
- SLI/SLO liên quan: `error_rate_pct` — objective ≤ 2%, target 99.0% (`config/slo.yaml`); panel `errors` trong `config/dashboard.yaml` có threshold `error_rate_pct lte 2`.
- Điều kiện và thời gian duy trì: `error_rate_pct` (từ `GET /metrics` hoặc panel Errors) > 2%, duy trì ≥ 5 phút, hoặc ≥ 3 lỗi cùng `error_type` trong 2 phút liên tiếp (bắt lỗi theo cụm, ví dụ dependency down đột ngột).
- Ảnh hưởng tới người dùng: request trả về `HTTPException 500` (xem `app/main.py` — exception handler trả `detail=error_type`), người dùng mất hoàn toàn câu trả lời thay vì chỉ chậm.
- Ba bước kiểm tra đầu tiên:
  1. Xem panel Errors → `error_breakdown` theo `error_type` để biết loại lỗi chiếm đa số (ví dụ `RuntimeError` ứng với "Vector store timeout" khi incident `tool_fail` bật, xem `app/mock_rag.py`).
  2. Tra `data/logs.jsonl` các dòng `request_failed`, lấy `correlation_id` và `payload.detail` để biết message lỗi cụ thể và request nào bị ảnh hưởng.
  3. Kiểm tra `GET /health` để biết incident nào đang bật (`incidents.rag_slow/tool_fail/cost_spike`), đối chiếu thời điểm bật với thời điểm lỗi bắt đầu tăng.
- Mitigation tạm thời: nếu `tool_fail` đang bật cho mục đích test → tắt bằng `POST /incidents/tool_fail/disable`; nếu là lỗi thật từ dependency → chuyển sang fallback trả lời chung, giới hạn retry, và thông báo mức độ ảnh hưởng cho người phụ trách feature liên quan.
- Owner: role "Logging & PII" phối hợp với role "Incident, Report & Demo".

## Alert 3

- Tên: `cost-token-budget-burn`
- Severity: Warning (P2)
- SLI/SLO liên quan: `daily_cost_usd` — objective ≤ 2.5 USD, target 100% (`config/slo.yaml`); panel `cost` (threshold `total lte 2.5`) và panel `tokens` (threshold `sum_by_field lte 50000`) trong `config/dashboard.yaml`.
- Điều kiện và thời gian duy trì: tổng `cost_usd` trong cửa sổ dashboard (60 phút) vượt 2.5 USD, hoặc tổng `tokens_in + tokens_out` vượt 50000 trong cùng cửa sổ — không cần chờ nhiều lần đo vì đây là ngưỡng tích lũy, cảnh báo ngay khi vượt.
- Ảnh hưởng tới người dùng: không ảnh hưởng trực tiếp trải nghiệm ngay lập tức, nhưng có rủi ro chi phí vận hành vượt ngân sách, có thể dẫn tới việc phải rate-limit hoặc tắt bớt tính năng nếu không kiểm soát kịp.
- Ba bước kiểm tra đầu tiên:
  1. Xem panel Cost và panel Tokens cùng lúc, xác định khung giờ cost/token tăng bất thường.
  2. Lọc các dòng `response_sent` trong `data/logs.jsonl` ở khung giờ đó, so sánh `cost_usd`/`tokens_in`/`tokens_out` từng request để tìm request bất thường (câu trả lời quá dài, hoặc bị lặp do retry).
  3. Kiểm tra `GET /health` xem incident `cost_spike` có đang bật (test) hay không; nếu không, xem `feature`/`model` nào trong log chiếm phần lớn cost.
- Mitigation tạm thời: tắt incident test nếu đang bật (`POST /incidents/cost_spike/disable`), giới hạn tạm thời số token output tối đa, hoặc áp rate limit cho feature/user gây spike cho tới khi xác định rõ nguyên nhân.
- Owner: role "Dashboard, SLO & Alert".
