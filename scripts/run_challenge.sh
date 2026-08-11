#!/usr/bin/env bash
# Chạy challenge chính thức và thu thập evidence.
# Cách dùng:  bash scripts/run_challenge.sh
#
# Script tự restart API để nạp route /dashboard, lấy baseline trước incident,
# bật incident theo config/challenge.json, chạy input chính thức, rồi tắt incident.
set -uo pipefail
cd "$(dirname "$0")/.."

PY=.venv/bin/python
EV=submission/evidence
mkdir -p "$EV"

echo "=== [0] Restart API để nạp route /dashboard ==="
# Dashboard đọc cửa sổ 60 phút của data/logs.jsonl. Log của những lần chạy trước
# vẫn nằm trong cửa sổ đó và sẽ làm "baseline" hiện latency của incident cũ.
# Xoay vòng sang file archive (KHÔNG xóa) để hai ảnh baseline/incident nói đúng sự thật.
if [ -s data/logs.jsonl ]; then
  ARCHIVE="data/logs_archive_$(date +%Y%m%d-%H%M%S).jsonl"
  mv data/logs.jsonl "$ARCHIVE"
  echo "Log trước đó được giữ tại $ARCHIVE ($(wc -l < "$ARCHIVE") dòng)"
fi

pkill -f "uvicorn app.main:app" 2>/dev/null
sleep 2
.venv/bin/uvicorn app.main:app --port 8000 --env-file .env > /tmp/uvicorn_challenge.log 2>&1 &
for i in $(seq 1 25); do
  sleep 1
  curl -s -m 2 http://127.0.0.1:8000/health >/dev/null 2>&1 && { echo "API sẵn sàng sau ${i}s"; break; }
done
curl -s http://127.0.0.1:8000/health | tee "$EV/health.json"; echo

echo
echo "=== [1] BASELINE trước incident ==="
$PY scripts/load_test.py --concurrency 5 2>&1 | tail -12
sleep 2
curl -s http://127.0.0.1:8000/metrics | tee "$EV/metrics_baseline.json"; echo
curl -s http://127.0.0.1:8000/dashboard -o "$EV/dashboard_baseline.html"
echo "-> đã lưu $EV/dashboard_baseline.html ($(grep -c 'VI PHẠM SLO' "$EV/dashboard_baseline.html") panel vi phạm)"
grep -o 'P95: <b>[0-9.]* ms</b>' "$EV/dashboard_baseline.html" || true

echo
echo "=== [2] BẬT incident chính thức (đọc config/challenge.json) ==="
$PY scripts/inject_incident.py 2>&1 | tee "$EV/incident_enabled.txt"

echo
echo "=== [3] Chạy input CHÍNH THỨC của challenge ==="
$PY scripts/load_test.py --challenge --concurrency 5 2>&1 | tee "$EV/challenge_load_test.txt"

echo
echo "=== [4] METRICS sau incident ==="
sleep 2
curl -s http://127.0.0.1:8000/metrics | tee "$EV/metrics_incident.json"; echo
curl -s http://127.0.0.1:8000/dashboard -o "$EV/dashboard_incident.html"
echo "-> đã lưu $EV/dashboard_incident.html ($(grep -c 'VI PHẠM SLO' "$EV/dashboard_incident.html") panel vi phạm)"
grep -o 'P95: <b>[0-9.]* ms</b>' "$EV/dashboard_incident.html" || true

echo
echo "=== [5] TẮT incident ==="
$PY scripts/inject_incident.py --disable 2>&1 | tee "$EV/incident_disabled.txt"

echo
echo "=== [6] Validators ==="
$PY scripts/validate_logs.py      2>&1 | tee "$EV/validate_logs.txt"
$PY scripts/validate_dashboard.py 2>&1 | tee "$EV/validate_dashboard.txt"

echo
echo "=== [7] Log chậm nhất của challenge (feature=monitoring) ==="
$PY - <<'EOF' | tee "$EV/slowest_challenge_logs.txt"
import json
from pathlib import Path

records = []
for line in Path("data/logs.jsonl").read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    try:
        records.append(json.loads(line))
    except ValueError:
        pass

by_cid = {}
for r in records:
    cid = r.get("correlation_id")
    if cid:
        by_cid.setdefault(cid, []).append(r)

rows = []
for cid, group in by_cid.items():
    sent = next((g for g in group if g.get("event") == "response_sent"), None)
    if sent and sent.get("feature") == "monitoring":
        rows.append((sent.get("latency_ms", 0), cid))

rows.sort(reverse=True)
print(f"Tổng request feature=monitoring: {len(rows)}")
for latency, cid in rows[:5]:
    print(f"\n--- {cid}  latency={latency}ms ---")
    for r in by_cid[cid]:
        print(json.dumps(r, ensure_ascii=False))
EOF

echo
echo "=== XONG. Evidence trong submission/evidence/ ==="
ls -la "$EV"
