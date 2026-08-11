# Báo cáo Day 13 Observability

## 1. Thông tin nhóm

- Tên nhóm:
- Repository URL:
- Commit SHA cuối:
- Thành viên và vai trò:

## 2. Kết quả kỹ thuật

- Điểm `validate_logs.py`: **100/100** — 0 record thiếu field, 0 record thiếu enrichment, 0 PII leak. Evidence: [validate_logs.txt](evidence/validate_logs.txt)
- Tổng số traces: (điền số trace trên Langfuse, tối thiểu 10)
- Số PII leak còn lại: **0**
- Link/đường dẫn dashboard: `http://localhost:8000/dashboard` — render bởi [app/dashboard.py](../app/dashboard.py), snapshot tại [dashboard_baseline.html](evidence/dashboard_baseline.html) và [dashboard_incident.html](evidence/dashboard_incident.html)

## 3. Logging và tracing

- Evidence correlation ID: [slowest_challenge_logs.txt](evidence/slowest_challenge_logs.txt) — mỗi request có một `correlation_id` (ví dụ `req-f0a33f79`) xuất hiện ở cả `request_received` và `response_sent`. Correlation ID được sinh trong [middleware.py](../app/middleware.py) và bind vào structlog contextvars nên mọi event trong cùng request đều thừa hưởng.
- Evidence PII redaction: log `request_received` đầu tiên trong [data/logs.jsonl](../data/logs.jsonl) cho thấy `"message_preview": "What is your refund policy? My email is [REDACTED_EMAIL]"`. Logic ở [app/pii.py](../app/pii.py) che email, số điện thoại (kể cả định dạng Việt Nam) và số thẻ trước khi ghi log.
- Evidence trace waterfall: (đường dẫn ảnh trace waterfall trên Langfuse)
- Giải thích một span đáng chú ý: span `retrieve` trong trace của request `feature=monitoring` khi incident `rag_slow` bật — span này chiếm ~2.5s trên tổng ~2.65s latency, tức gần như toàn bộ thời gian request. Span `generate` giữ nguyên ~150ms, chứng minh LLM không phải nguyên nhân.

## 4. Prompt versioning

- Prompt name: `day13-chat` (cấu hình qua `LANGFUSE_PROMPT_NAME`)
- Version/label baseline: v1 — labels `baseline`, `production`
- Version/label candidate: v2 — label `candidate`, thêm ràng buộc "at most three sentences and cite the docs"
- Trace ID của mỗi version: (điền 2 trace ID từ Langfuse)
- Bằng chứng đổi label hoặc rollback: chạy `python scripts/manage_prompts.py promote 2` rồi `rollback 1`; script in ra label `production` trước và sau mỗi lần đổi. Xem [scripts/manage_prompts.py](../scripts/manage_prompts.py).

Trace metadata ghi `prompt_name`, `prompt_label`, `prompt_version`, `prompt_source` ([app/agent.py](../app/agent.py)). Khi Langfuse không khả dụng, `prompt_source` là `local-fallback` chứ không giả vờ đã lấy được prompt managed — xem [app/prompt_management.py](../app/prompt_management.py).

## 5. Dashboard, SLO và alerts

- Kết quả `validate_dashboard.py`: **HỢP LỆ: 6/6 panel** — [validate_dashboard.txt](evidence/validate_dashboard.txt)
- Evidence dashboard: [dashboard_baseline.html](evidence/dashboard_baseline.html) (trước incident) và [dashboard_incident.html](evidence/dashboard_incident.html) (trong incident). Mỗi panel hiện tên, đơn vị, threshold và trạng thái `OK` / `VI PHẠM SLO`.

### SLO đã chọn và lý do

Định nghĩa tại [config/slo.yaml](../config/slo.yaml):

| SLI | Objective | Lý do |
|---|---|---|
| `latency_p95_ms` | 2000ms | Lấy đúng `latency_threshold_ms` trong [config/challenge.json](../config/challenge.json). Baseline p95 ~500ms nên còn nhiều biên; `rag_slow` đẩy p95 lên 2650ms nên vượt rõ ràng. |
| `error_rate_pct` | 2% | Fake LLM không tự sinh lỗi, error chỉ đến từ dependency. Vượt 2% gần như chắc chắn là hỏng thật, không phải nhiễu. |
| `daily_cost_usd` | 2.5 USD | ~1000 request ở mức trung bình ~0.0025 USD/request. Đủ cho nhịp lab và đủ chặt để `cost_spike` (output token x4) lộ ra trong ngày. |
| `quality_score_avg` | 0.75 | Baseline đo được 0.88; ngưỡng 0.75 chỉ kêu khi câu trả lời thực sự mất context hoặc bị redact nhiều. |

**Một thay đổi có chủ đích với contract:** [config/dashboard.yaml](../config/dashboard.yaml) mặc định đặt ngưỡng panel latency là 3000ms, trong khi `challenge.json` do Lab Coach release quy định `latency_threshold_ms: 2000`. Giữ 3000ms thì panel Latency vẫn báo `OK` ở 2650ms giữa lúc incident đang chạy — dashboard không phản ánh được triệu chứng. Nhóm chỉnh về 2000ms để khớp giá trị chính thức. Các panel còn lại giữ nguyên contract, kể cả panel Traffic (báo vi phạm khi lab chạy theo burst ngắn) vì sửa nó chỉ để ảnh đẹp hơn là điều `DASHBOARD_SETUP.md` cấm.

### Alert rules và runbook

Ba alert symptom-based tại [config/alert_rules.yaml](../config/alert_rules.yaml), runbook đầy đủ tại [docs/alerts.md](../docs/alerts.md):

| Alert | Điều kiện | Severity | Owner |
|---|---|---|---|
| `HighLatencyP95` | p95(latency_ms) > 2000 for 5m | warning | role-dashboard-slo-alert |
| `ErrorRateSpike` | error_rate > 2% for 2m | critical | role-incident-report-demo |
| `CostBudgetBurn` | daily_cost_usd > 2.5 for 30m | warning | role-dashboard-slo-alert |

Cả ba đều kêu theo cái người dùng cảm nhận (chậm, lỗi, tốn tiền), không kêu theo tên component nội bộ. Mỗi runbook có: triệu chứng, lý do chọn ngưỡng, 4 bước chẩn đoán theo luồng Metrics → Traces → Logs, cách khắc phục và cách xác minh đã hết.

## 6. Điều tra challenge

- **Challenge ID:** `day13-k4-observability-v1` (cohort K4, seed 1304, affected feature `monitoring`)

- **Triệu chứng từ metrics.** So [metrics_baseline.json](evidence/metrics_baseline.json) với [metrics_incident.json](evidence/metrics_incident.json):

  | Chỉ số | Baseline | Sau incident |
  |---|---|---|
  | latency_p50 | 150.0ms | 150.0ms |
  | latency_p95 | 497.0ms | **2650.0ms** |
  | error_breakdown | `{}` | `{}` |
  | avg_cost_usd | 0.0021 | 0.0021 |

  p95 tăng hơn 5 lần trong khi p50, error rate và cost **không đổi**. Đây là dấu hiệu kinh điển của tail latency: chỉ một nhóm request bị ảnh hưởng, không phải toàn hệ thống chậm đi, và không phải vấn đề chi phí hay lỗi.

- **Trace ID liên quan:** (điền trace ID trên Langfuse của request `req-f0a33f79`)

  Trên trace waterfall, span `retrieve` chiếm ~2.5s trên tổng 2.65s; span `generate` vẫn ~150ms như baseline. Điều này khoanh vùng nguyên nhân vào bước retrieval, loại trừ LLM.

- **Log line/correlation ID liên quan.** Từ [slowest_challenge_logs.txt](evidence/slowest_challenge_logs.txt), cả 5 request `feature=monitoring` đều có `latency_ms` đúng bằng 2650 — một con số **quá đều** để là nhiễu tự nhiên:

  ```json
  {"event": "response_sent", "latency_ms": 2650, "feature": "monitoring",
   "correlation_id": "req-f0a33f79", "tokens_in": 82, "tokens_out": 82,
   "cost_usd": 0.001476, "quality_score": 0.8, ...}
  ```

  Đối chiếu baseline: cùng `feature`, cùng model, `latency_ms` chỉ 150ms. Chênh lệch ~2500ms là hằng số, không phải phân phối — tức có một khoảng chờ cố định được chèn vào, không phải hệ thống quá tải.

- **Root cause.** Incident `rag_slow` — [app/mock_rag.py:18](../app/mock_rag.py#L18) gọi `time.sleep(2.5)` trong hàm `retrieve()` khi `STATE["rag_slow"]` bật. Ba bằng chứng khớp nhau: metrics cho thấy p95 tăng mà p50 không đổi (chỉ request có retrieval bị ảnh hưởng), trace chỉ đúng span `retrieve`, log cho thấy độ trễ cộng thêm là hằng số 2500ms. Bằng chứng bật/tắt: [incident_enabled.txt](evidence/incident_enabled.txt) và [incident_disabled.txt](evidence/incident_disabled.txt).

- **Fix action.** Tắt incident: `python scripts/inject_incident.py --disable`. Trong hệ thống thật, tương đương với việc đặt timeout cho bước retrieval (ví dụ 500ms) và trả lời không cần context thay vì để request treo — degrade một phần tốt hơn là hỏng toàn bộ.

- **Preventive measure.**
  1. Alert `HighLatencyP95` ở ngưỡng 2000ms/5m đã bắt được đúng kịch bản này (2650ms > 2000ms).
  2. Thêm timeout + circuit breaker cho vector store để một dependency chậm không kéo theo toàn bộ request.
  3. Instrument riêng `retrieval_ms` như một field trong log `response_sent`, để phân biệt được "chậm ở retrieval" và "chậm ở generation" mà không cần mở trace.
  4. Theo dõi tỉ lệ p95/p50 như một chỉ số phái sinh: tỉ lệ này vọt lên là dấu hiệu tail latency ngay cả khi p95 tuyệt đối chưa vượt ngưỡng.

## 7. Đóng góp cá nhân

Với mỗi thành viên, ghi rõ nhiệm vụ và link commit/PR tương ứng.

| Thành viên | Phần việc | Commit/PR | Điều đã học |
|---|---|---|---|
| | | | |
