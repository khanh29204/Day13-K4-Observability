# Alert và Runbook

Ba alert được định nghĩa tại [config/alert_rules.yaml](../config/alert_rules.yaml), ngưỡng lấy từ [config/slo.yaml](../config/slo.yaml). Tất cả đều là symptom-based: kêu theo cái người dùng cảm nhận (chậm, lỗi, tốn tiền), không kêu theo nguyên nhân nội bộ.

Luồng chẩn đoán chung luôn theo thứ tự **Metrics → Traces → Logs**:

```bash
curl -s localhost:8000/metrics | jq          # 1. Metrics: triệu chứng ở đâu
open http://localhost:8000/dashboard          # 1b. Dashboard 6 panel, cửa sổ 60 phút
# 2. Traces: mở Langfuse, sort theo latency giảm dần, xem span nào ăn thời gian
# 3. Logs: lọc theo correlation_id lấy từ trace
jq -c 'select(.correlation_id == "<ID>")' data/logs.jsonl
```

---

## Alert 1

**HighLatencyP95** — `p95(latency_ms) > 2000` trong 5 phút, severity `warning`, owner `role-dashboard-slo-alert`.

**Triệu chứng.** Người dùng thấy câu trả lời trả về chậm rõ rệt. Panel Latency trên dashboard chuyển sang `VI PHẠM SLO`.

**Vì sao ngưỡng này.** 2000ms là giá trị `latency_threshold_ms` trong [config/challenge.json](../config/challenge.json) — mức Lab Coach định nghĩa là "chậm". Baseline đo được p50 ~150ms và p95 ~500ms nên còn nhiều biên; ngược lại `rag_slow` đẩy p95 lên ~2650ms, vượt ngưỡng rõ ràng. Cửa sổ 5 phút để một request chậm lẻ không đánh thức người trực, nhưng sự cố kéo dài thì chắc chắn vượt.

**Chẩn đoán.**

1. `curl -s localhost:8000/metrics | jq '.latency'` — xác nhận p95 tăng, và xem p50 có tăng theo không. p50 bình thường mà p95 vọt lên nghĩa là chỉ một nhóm request bị ảnh hưởng.
2. Trên Langfuse, sort trace theo latency giảm dần. Mở trace chậm nhất và so sánh thời gian từng span: `retrieve` / `generate` / `tool`. Span nào chiếm phần lớn thời gian chính là nghi phạm.
3. Lấy `correlation_id` từ trace đó rồi lọc log để xem chi tiết: số document trả về, `retrieval_ms`, có bị retry hay không.
4. Kiểm tra có incident nào đang bật: `curl -s localhost:8000/metrics | jq '.incidents'`.

**Nguyên nhân thường gặp.** Kịch bản `rag_slow` cộng thêm khoảng 2.5s vào bước retrieval; vector store trả chậm; số document truy hồi tăng bất thường.

**Khắc phục.** Nếu do incident đang bật, tắt nó: `curl -X POST localhost:8000/incidents/rag_slow/disable`. Nếu do phía vector store, giảm `top_k`, đặt timeout cho bước retrieval và trả lời không cần context thay vì treo request.

**Xác minh đã hết.** p95 quay lại dưới 2000ms và giữ được qua 2 cửa sổ 5 phút liên tiếp.

---

## Alert 2

**ErrorRateSpike** — `error_rate > 2%` trong 2 phút, severity `critical`, owner `role-incident-report-demo`.

**Triệu chứng.** Người dùng nhận 5xx. Panel Errors hiện breakdown theo `error_type`.

**Vì sao ngưỡng này.** Fake LLM không tự sinh lỗi, nên error chỉ đến từ dependency (ví dụ vector store timeout). 2% đã rất rộng; vượt mức đó gần như chắc chắn là hỏng thật, không phải nhiễu. Cửa sổ 2 phút và mức `critical` vì lỗi là thứ người dùng thấy ngay, không chờ được 5 phút.

**Chẩn đoán.**

1. `curl -s localhost:8000/metrics | jq '.errors'` — xem `error_type` nào chiếm đa số. Một loại duy nhất chỉ về một dependency; nhiều loại rải rác chỉ về vấn đề hạ tầng chung.
2. Trên Langfuse, lọc trace có status lỗi, xem span nào ném exception.
3. Lọc log theo `correlation_id` của trace lỗi và đọc `error_type`, `error_message`:

   ```bash
   jq -c 'select(.event == "request_failed")' data/logs.jsonl | tail -20
   ```

4. Kiểm tra incident đang bật: `tool_fail` làm bước tool/retrieval ném lỗi.

**Khắc phục.** Tắt incident nếu là nguồn gốc: `curl -X POST localhost:8000/incidents/tool_fail/disable`. Nếu dependency thật đang hỏng, thêm retry có backoff cho lỗi tạm thời, và fallback trả lời không cần context để lỗi một phần không thành lỗi toàn bộ request.

**Escalation.** Nếu error rate vẫn trên 2% sau 10 phút xử lý, chuyển cho người phụ trách dependency đó kèm danh sách `correlation_id` mẫu.

**Xác minh đã hết.** error rate về 0 và không có `request_failed` mới trong 5 phút.

---

## Alert 3

**CostBudgetBurn** — `daily_cost_usd > 2.5` giữ 30 phút, severity `warning`, owner `role-dashboard-slo-alert`.

**Triệu chứng.** Không ai phàn nàn, nhưng hoá đơn tăng. Panel Cost dốc lên bất thường trong khi panel Traffic đi ngang.

**Vì sao ngưỡng này.** 2.5 USD/ngày tương đương khoảng 1000 request ở mức trung bình ~0.0025 USD/request, đủ cho nhịp lab. Cost là chỉ số tích luỹ nên phản ứng theo phút chỉ tạo nhiễu; 30 phút vẫn kịp chặn một ngày cháy ngân sách.

**Chẩn đoán.**

1. Đối chiếu panel Cost với panel Traffic. Cost tăng mà traffic không tăng nghĩa là cost trên mỗi request tăng, không phải do tải.
2. So `tokens_out` với baseline:

   ```bash
   jq -s 'map(select(.event=="response_sent")) | {n: length, avg_out: (map(.tokens_out) | add / length)}' data/logs.jsonl
   ```

3. Trên Langfuse, mở trace đắt nhất và xem prompt version nào đang dùng (`prompt_version`, `prompt_label` trong metadata). Một prompt mới dài hơn hoặc sinh dài hơn là nguyên nhân phổ biến.
4. Kiểm tra incident `cost_spike` có đang bật không.

**Khắc phục.** Tắt incident: `curl -X POST localhost:8000/incidents/cost_spike/disable`. Nếu do prompt version mới, rollback label `production` về version cũ:

```bash
python scripts/manage_prompts.py rollback 1
```

Nếu do hành vi hợp lệ nhưng tốn kém, đặt `max_tokens` và cắt bớt context trước khi gửi.

**Xác minh đã hết.** Cost trên mỗi request và `tokens_out` trung bình quay về mức baseline; tổng cost ngày ngừng dốc.
