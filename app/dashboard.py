from __future__ import annotations

import html
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from .incidents import STATE

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_CONFIG_PATH = REPO_ROOT / "config" / "dashboard.yaml"
SLO_CONFIG_PATH = REPO_ROOT / "config" / "slo.yaml"
ALERT_RULES_PATH = REPO_ROOT / "config" / "alert_rules.yaml"
LOGS_PATH = REPO_ROOT / "data" / "logs.jsonl"

# Panel SLO vi phạm -> alert tương ứng trong config/alert_rules.yaml (theo index)
# -> incident practice gây ra triệu chứng đó -> action "xử lý ngay" khi giả lập.
PANEL_ALERT_MAP: dict[str, tuple[int, str]] = {
    "latency": (0, "rag_slow"),
    "errors": (1, "tool_fail"),
    "cost": (2, "cost_spike"),
    "tokens": (2, "cost_spike"),
}


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _load_events(logs_path: Path, window_start: datetime) -> list[dict]:
    if not logs_path.exists():
        return []
    events = []
    for line in logs_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = __import__("json").loads(line)
        except ValueError:
            continue
        ts = record.get("ts")
        if not ts:
            continue
        try:
            parsed = _parse_ts(ts)
        except ValueError:
            continue
        if parsed >= window_start:
            record["_ts"] = parsed
            events.append(record)
    return events


def _percentile(values: list[float], pct: int) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def _bucket_by_minute(events: list[dict], value_field: str | None = None) -> dict[str, float]:
    buckets: dict[str, float] = defaultdict(float)
    for event in events:
        key = event["_ts"].strftime("%H:%M")
        buckets[key] += event[value_field] if value_field else 1
    return dict(sorted(buckets.items()))


def compute_panels(config: dict, window_minutes: int, events: list[dict]) -> dict[str, dict]:
    responses = [e for e in events if e.get("event") == "response_sent"]
    requests_received = [e for e in events if e.get("event") == "request_received"]
    failures = [e for e in events if e.get("event") == "request_failed"]

    panels: dict[str, dict] = {}

    latencies = [e["latency_ms"] for e in responses if e.get("latency_ms") is not None]
    panels["latency"] = {
        "p50": round(_percentile(latencies, 50), 1),
        "p95": round(_percentile(latencies, 95), 1),
        "p99": round(_percentile(latencies, 99), 1),
        "series": _bucket_by_minute(responses, "latency_ms"),
        "count": len(latencies),
    }

    req_count = len(requests_received)
    panels["traffic"] = {
        "count": req_count,
        "rate_per_minute": round(req_count / window_minutes, 2) if window_minutes else 0.0,
        "series": _bucket_by_minute(requests_received),
    }

    error_rate = (len(failures) / req_count * 100) if req_count else 0.0
    panels["errors"] = {
        "error_rate_pct": round(error_rate, 2),
        "failed": len(failures),
        "total": req_count,
        "breakdown": dict(Counter(e.get("error_type", "unknown") for e in failures)),
    }

    total_cost = sum(e.get("cost_usd", 0) or 0 for e in responses)
    panels["cost"] = {
        "total": round(total_cost, 4),
        "series": _bucket_by_minute(responses, "cost_usd"),
    }

    panels["tokens"] = {
        "tokens_in": sum(e.get("tokens_in", 0) or 0 for e in responses),
        "tokens_out": sum(e.get("tokens_out", 0) or 0 for e in responses),
    }

    quality_scores = [e["quality_score"] for e in responses if e.get("quality_score") is not None]
    panels["quality"] = {
        "mean": round(sum(quality_scores) / len(quality_scores), 3) if quality_scores else 0.0,
        "count": len(quality_scores),
    }

    return panels


def _panel_value(panel_id: str, computed: dict, aggregation: str) -> float:
    mapping = {
        ("latency", "p50"): computed["latency"]["p50"],
        ("latency", "p95"): computed["latency"]["p95"],
        ("latency", "p99"): computed["latency"]["p99"],
        ("traffic", "rate_per_minute"): computed["traffic"]["rate_per_minute"],
        ("traffic", "count"): computed["traffic"]["count"],
        ("errors", "error_rate_pct"): computed["errors"]["error_rate_pct"],
        ("cost", "total"): computed["cost"]["total"],
        ("tokens", "sum_by_field"): max(computed["tokens"]["tokens_in"], computed["tokens"]["tokens_out"]),
        ("quality", "mean"): computed["quality"]["mean"],
    }
    return mapping.get((panel_id, aggregation), 0.0)


def _threshold_status(operator: str, value: float, threshold: float) -> bool:
    if operator == "lte":
        return value <= threshold
    return value >= threshold


def _bars_svg(series: dict[str, float], width: int = 480, height: int = 120, color: str = "#5b8def") -> str:
    if not series:
        return '<div class="empty">Không có dữ liệu trong time range.</div>'
    values = list(series.values())
    labels = list(series.keys())
    max_val = max(values) or 1
    bar_w = width / max(len(values), 1)
    bars = []
    for i, (label, val) in enumerate(zip(labels, values)):
        bar_h = (val / max_val) * (height - 24)
        x = i * bar_w + 2
        y = height - bar_h - 18
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w - 4:.1f}" height="{bar_h:.1f}" fill="{color}" rx="2"/>'
            f'<text x="{x + (bar_w - 4) / 2:.1f}" y="{height - 4}" font-size="9" text-anchor="middle" fill="#666">{label}</text>'
        )
    return f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}">{"".join(bars)}</svg>'


PANEL_UNITS = {
    "latency": "ms",
    "traffic": "requests/phút",
    "errors": "%",
    "cost": "USD",
    "tokens": "tokens",
    "quality": "score (0-1)",
}


def _alert_banner(panel_id: str, alerts: list[dict]) -> str:
    mapping = PANEL_ALERT_MAP.get(panel_id)
    if not mapping:
        return ""
    alert_index, incident_name = mapping
    if alert_index >= len(alerts):
        return ""
    alert = alerts[alert_index]
    return f"""
    <div class="alert-banner">
      <div><b>⚠ {alert.get('name', 'alert')}</b> ({alert.get('severity', 'unknown')}) — {alert.get('condition', '')}</div>
      <div class="alert-runbook">Runbook: {alert.get('runbook', '')}</div>
      <button class="mitigate-btn" data-incident="{incident_name}" data-action="disable">
        Xử lý ngay (tắt {incident_name})
      </button>
    </div>
    """


def render_dashboard_html() -> str:
    config = _load_yaml(DASHBOARD_CONFIG_PATH)["dashboard"]
    slo = _load_yaml(SLO_CONFIG_PATH) if SLO_CONFIG_PATH.exists() else {}
    alert_rules = _load_yaml(ALERT_RULES_PATH) if ALERT_RULES_PATH.exists() else {}
    alerts = alert_rules.get("alerts", []) if isinstance(alert_rules, dict) else []
    window_minutes = config["time_range_minutes"]
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(minutes=window_minutes)
    events = _load_events(LOGS_PATH, window_start)
    computed = compute_panels(config, window_minutes, events)

    panel_cards = []
    for panel in config["panels"]:
        pid = panel["id"]
        threshold = panel["threshold"]
        agg = threshold["aggregation"]
        current = _panel_value(pid, computed, agg)
        ok = _threshold_status(threshold["operator"], current, threshold["value"])
        status_label = "OK" if ok else "VI PHẠM SLO"
        status_color = "#1a9c5c" if ok else "#d1444a"
        op_symbol = "&le;" if threshold["operator"] == "lte" else "&ge;"

        detail_rows = ""
        chart = ""
        if pid == "latency":
            detail_rows = (
                f"<div>P50: <b>{computed['latency']['p50']} ms</b></div>"
                f"<div>P95: <b>{computed['latency']['p95']} ms</b></div>"
                f"<div>P99: <b>{computed['latency']['p99']} ms</b></div>"
            )
            chart = _bars_svg(computed["latency"]["series"], color="#5b8def")
        elif pid == "traffic":
            detail_rows = (
                f"<div>Tổng request: <b>{computed['traffic']['count']}</b></div>"
                f"<div>Rate: <b>{computed['traffic']['rate_per_minute']} req/phút</b></div>"
            )
            chart = _bars_svg(computed["traffic"]["series"], color="#7c5bef")
        elif pid == "errors":
            breakdown = ", ".join(f"{k}: {v}" for k, v in computed["errors"]["breakdown"].items()) or "không có lỗi"
            detail_rows = (
                f"<div>Error rate: <b>{computed['errors']['error_rate_pct']}%</b> "
                f"({computed['errors']['failed']}/{computed['errors']['total']})</div>"
                f"<div>Breakdown: {breakdown}</div>"
            )
        elif pid == "cost":
            detail_rows = f"<div>Tổng cost: <b>${computed['cost']['total']}</b></div>"
            chart = _bars_svg(computed["cost"]["series"], color="#e0a63e")
        elif pid == "tokens":
            detail_rows = (
                f"<div>Tokens in: <b>{computed['tokens']['tokens_in']}</b></div>"
                f"<div>Tokens out: <b>{computed['tokens']['tokens_out']}</b></div>"
            )
        elif pid == "quality":
            detail_rows = (
                f"<div>Mean quality: <b>{computed['quality']['mean']}</b> "
                f"(n={computed['quality']['count']})</div>"
            )

        banner = "" if ok else _alert_banner(pid, alerts)
        panel_cards.append(
            f"""
            <section class="panel">
              <header>
                <h2>{panel['title']}</h2>
                <span class="badge" style="background:{status_color}">{status_label}</span>
              </header>
              <div class="unit">Đơn vị: {PANEL_UNITS.get(pid, '')}</div>
              <div class="detail">{detail_rows}</div>
              <div class="chart">{chart}</div>
              <footer>Threshold ({agg}): {op_symbol} {threshold['value']}  |  Hiện tại: {current}</footer>
              {banner}
            </section>
            """
        )

    slo_summary = ""
    if slo:
        rows = "".join(
            f"<tr><td>{name}</td><td>{sli.get('objective')}</td><td>{sli.get('target')}%</td></tr>"
            for name, sli in slo.get("slis", {}).items()
        )
        slo_summary = f"""
        <section class="panel slo">
          <header><h2>SLO ({slo.get('service', '')}, window {slo.get('window', '')})</h2></header>
          <table><tr><th>SLI</th><th>Objective</th><th>Target</th></tr>{rows}</table>
        </section>
        """

    generated_at = now.strftime("%Y-%m-%d %H:%M:%S UTC")
    return f"""
    <meta http-equiv="refresh" content="{config['refresh_seconds']}">
    <title>{config['title']}</title>
    <style>
      body {{ font-family: -apple-system, sans-serif; background: #f5f6fa; color: #1c1f26; margin: 0; padding: 24px; }}
      h1 {{ margin-bottom: 4px; }}
      .meta {{ color: #666; margin-bottom: 20px; }}
      .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 16px; }}
      .panel {{ background: white; border-radius: 10px; padding: 16px 18px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
      .panel header {{ display: flex; justify-content: space-between; align-items: center; }}
      .panel h2 {{ font-size: 16px; margin: 0; }}
      .badge {{ color: white; font-size: 11px; padding: 3px 8px; border-radius: 12px; font-weight: 600; }}
      .unit {{ color: #888; font-size: 12px; margin: 4px 0; }}
      .detail {{ font-size: 14px; line-height: 1.6; }}
      .chart {{ margin-top: 8px; }}
      footer {{ margin-top: 10px; font-size: 12px; color: #555; border-top: 1px solid #eee; padding-top: 6px; }}
      table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
      td, th {{ border-bottom: 1px solid #eee; padding: 4px 6px; text-align: left; }}
      .empty {{ color: #999; font-size: 12px; }}
      .toolbar {{ display: flex; gap: 16px; flex-wrap: wrap; margin-bottom: 16px; }}
      .toolbar .panel {{ flex: 1; min-width: 320px; }}
      .chat-form {{ display: flex; flex-wrap: wrap; gap: 8px; }}
      .chat-form input, .chat-form select {{ padding: 6px 8px; border: 1px solid #ddd; border-radius: 6px; font-size: 13px; }}
      .chat-form input[name="message"] {{ flex: 1 1 100%; }}
      .chat-form button {{ background: #5b8def; color: white; border: none; border-radius: 6px; padding: 7px 14px; cursor: pointer; }}
      .chat-form button:disabled {{ opacity: 0.6; cursor: default; }}
      .chat-status {{ margin-top: 8px; font-size: 12px; color: #666; }}
      .chat-answer {{ margin-top: 10px; background: #eef1f8; border-radius: 8px; padding: 10px 12px; font-size: 13px; line-height: 1.5; }}
      .chat-answer .meta-line {{ color: #666; font-size: 11px; margin-top: 6px; }}
      .incident-row {{ display: flex; justify-content: space-between; align-items: center; padding: 6px 0; border-bottom: 1px solid #f0f0f0; font-size: 13px; }}
      .incident-row:last-child {{ border-bottom: none; }}
      .incident-state {{ font-weight: 600; }}
      .incident-state.on {{ color: #d1444a; }}
      .incident-state.off {{ color: #1a9c5c; }}
      .toggle-btn {{ border: 1px solid #ccc; background: white; border-radius: 6px; padding: 4px 10px; cursor: pointer; font-size: 12px; }}
      .alert-banner {{ margin-top: 10px; background: #fdecec; border: 1px solid #f3b7b7; border-radius: 8px; padding: 10px 12px; font-size: 13px; }}
      .alert-runbook {{ color: #7a2c2c; margin: 4px 0; }}
      .mitigate-btn {{ background: #d1444a; color: white; border: none; border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer; }}
      .top-links {{ margin-bottom: 12px; }}
      .top-links a {{ color: #5b8def; text-decoration: none; font-size: 13px; margin-right: 12px; }}
    </style>
    <h1>{config['title']}</h1>
    <div class="meta">Time range: {window_minutes} phút gần nhất | Refresh: {config['refresh_seconds']}s | Generated: {generated_at} | Nguồn: data/logs.jsonl</div>
    <div class="top-links"><a href="/logs">Xem log chi tiết →</a></div>

    <div class="toolbar">
      <section class="panel chat-panel">
        <header><h2>Gửi thử một chat request</h2></header>
        <form id="chat-form" class="chat-form">
          <input name="user_id" placeholder="user_id" value="demo-user" required>
          <input name="session_id" placeholder="session_id" value="demo-session" required>
          <select name="feature">
            <option value="qa">qa</option>
            <option value="summary">summary</option>
            <option value="monitoring">monitoring</option>
          </select>
          <input name="message" placeholder="message" value="Explain why metrics traces and logs work together." required>
          <button type="submit">Gửi &amp; làm mới dashboard</button>
        </form>
        <div id="chat-status" class="chat-status">Gửi request để xem panel cập nhật ngay từ data/logs.jsonl.</div>
        <div id="chat-answer" class="chat-answer" style="display:none"></div>
      </section>

      <section class="panel incident-panel">
        <header><h2>Giả lập SLI vi phạm (incident control)</h2></header>
        {"".join(
            f'''<div class="incident-row">
                  <span>{name} <span class="incident-state {'on' if is_on else 'off'}">{'BẬT' if is_on else 'TẮT'}</span></span>
                  <button class="toggle-btn" data-incident="{name}" data-action="{'disable' if is_on else 'enable'}">
                    {'Tắt' if is_on else 'Bật để giả lập'}
                  </button>
                </div>'''
            for name, is_on in STATE.items()
        )}
      </section>
    </div>

    <div class="grid">
      {''.join(panel_cards)}
      {slo_summary}
    </div>

    <script>
      (function () {{
        const pending = sessionStorage.getItem('lastChatAnswer');
        if (pending) {{
          sessionStorage.removeItem('lastChatAnswer');
          try {{
            const data = JSON.parse(pending);
            const answerBox = document.getElementById('chat-answer');
            answerBox.style.display = 'block';
            answerBox.innerHTML =
              '<div>' + data.answer.replace(/</g, '&lt;') + '</div>' +
              '<div class="meta-line">correlation_id: ' + data.correlation_id +
              ' | latency: ' + data.latency_ms + 'ms' +
              ' | tokens in/out: ' + data.tokens_in + '/' + data.tokens_out +
              ' | cost: $' + data.cost_usd +
              ' | quality: ' + data.quality_score + '</div>';
            document.getElementById('chat-status').textContent = 'Đã ghi log, panel đã được làm mới.';
          }} catch (err) {{ /* ignore malformed sessionStorage entry */ }}
        }}
      }})();

      document.getElementById('chat-form').addEventListener('submit', async (e) => {{
        e.preventDefault();
        const form = e.target;
        const status = document.getElementById('chat-status');
        const btn = form.querySelector('button');
        const payload = {{
          user_id: form.user_id.value,
          session_id: form.session_id.value,
          feature: form.feature.value,
          message: form.message.value,
        }};
        btn.disabled = true;
        status.textContent = 'Đang gửi...';
        try {{
          const res = await fetch('/chat', {{
            method: 'POST',
            headers: {{'Content-Type': 'application/json'}},
            body: JSON.stringify(payload),
          }});
          if (!res.ok) throw new Error('HTTP ' + res.status);
          const data = await res.json();
          sessionStorage.setItem('lastChatAnswer', JSON.stringify(data));
          status.textContent = 'Đã ghi log, đang làm mới dashboard...';
          location.reload();
        }} catch (err) {{
          status.textContent = 'Lỗi: ' + err.message;
          btn.disabled = false;
        }}
      }});

      document.querySelectorAll('[data-incident]').forEach((btn) => {{
        btn.addEventListener('click', async () => {{
          const name = btn.dataset.incident;
          const action = btn.dataset.action;
          btn.disabled = true;
          try {{
            const res = await fetch(`/incidents/${{name}}/${{action}}`, {{method: 'POST'}});
            if (!res.ok) throw new Error('HTTP ' + res.status);
            location.reload();
          }} catch (err) {{
            alert('Lỗi khi đổi trạng thái incident: ' + err.message);
            btn.disabled = false;
          }}
        }});
      }});
    </script>
    """


LOG_TABLE_FIELDS = (
    "ts",
    "level",
    "event",
    "correlation_id",
    "session_id",
    "feature",
    "latency_ms",
    "error_type",
)


def _log_message_preview(record: dict) -> str:
    payload = record.get("payload") or {}
    return (
        payload.get("message_preview")
        or payload.get("answer_preview")
        or payload.get("detail")
        or ""
    )


def _read_log_records(
    limit: int,
    event: str | None,
    correlation_id: str | None,
    session_id: str | None = None,
) -> list[dict]:
    if not LOGS_PATH.exists():
        return []
    records: list[dict] = []
    for line in LOGS_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if event and record.get("event") != event:
            continue
        if correlation_id and record.get("correlation_id") != correlation_id:
            continue
        if session_id and record.get("session_id") != session_id:
            continue
        records.append(record)
    records.reverse()  # mới nhất trước
    return records[:limit]


def render_logs_html(
    limit: int = 200,
    event: str | None = None,
    correlation_id: str | None = None,
    session_id: str | None = None,
) -> str:
    records = _read_log_records(limit=limit, event=event, correlation_id=correlation_id, session_id=session_id)
    column_count = len(LOG_TABLE_FIELDS) + 2  # + toggle + message

    def esc(value: Any) -> str:
        return html.escape(str(value)) if value is not None else ""

    row_chunks = []
    for i, record in enumerate(records):
        full_json = esc(json.dumps(record, ensure_ascii=False, indent=2))
        row_chunks.append(
            "<tr class=\"log-row\" data-target=\"detail-"
            + str(i)
            + "\">"
            + '<td><button type="button" class="expand-btn">▸</button></td>'
            + "".join(f"<td>{esc(record.get(field, ''))}</td>" for field in LOG_TABLE_FIELDS)
            + f"<td>{esc(_log_message_preview(record))}</td>"
            + "</tr>"
            + f'<tr id="detail-{i}" class="detail-row" style="display:none">'
            + f'<td colspan="{column_count}"><pre class="full-record">{full_json}</pre></td>'
            + "</tr>"
        )
    rows = "".join(row_chunks)
    if not rows:
        rows = f'<tr><td colspan="{column_count}" class="empty">Không có log khớp bộ lọc.</td></tr>'

    return f"""
    <title>Logs — {LOGS_PATH}</title>
    <style>
      body {{ font-family: -apple-system, sans-serif; background: #f5f6fa; color: #1c1f26; margin: 0; padding: 24px; }}
      h1 {{ margin-bottom: 4px; }}
      .meta {{ color: #666; margin-bottom: 16px; }}
      .top-links a {{ color: #5b8def; text-decoration: none; font-size: 13px; }}
      form.filters {{ display: flex; gap: 8px; margin: 12px 0; flex-wrap: wrap; }}
      form.filters input {{ padding: 6px 8px; border: 1px solid #ddd; border-radius: 6px; font-size: 13px; }}
      form.filters button {{ background: #5b8def; color: white; border: none; border-radius: 6px; padding: 6px 12px; cursor: pointer; }}
      table {{ width: 100%; border-collapse: collapse; font-size: 12px; background: white; border-radius: 8px; overflow: hidden; }}
      th, td {{ border-bottom: 1px solid #eee; padding: 6px 8px; text-align: left; white-space: nowrap; }}
      td:last-child, th:last-child {{ white-space: normal; }}
      th {{ background: #eef1f8; position: sticky; top: 0; }}
      .empty {{ color: #999; text-align: center; }}
      .wrap {{ overflow-x: auto; }}
      .log-row {{ cursor: pointer; }}
      .log-row:hover {{ background: #f7f9ff; }}
      .expand-btn {{ border: none; background: none; cursor: pointer; font-size: 12px; color: #5b8def; }}
      .detail-row td {{ background: #1c1f26; white-space: normal; }}
      .full-record {{ color: #d7dbe0; font-size: 12px; margin: 0; padding: 10px; white-space: pre-wrap; word-break: break-word; }}
    </style>
    <h1>Log gần nhất</h1>
    <div class="top-links"><a href="/dashboard">← Về dashboard</a></div>
    <div class="meta">Nguồn: {LOGS_PATH} | Hiển thị tối đa {limit} dòng, mới nhất trước | Log đã được scrub PII trước khi ghi (xem app/logging_config.py).</div>
    <form class="filters" method="get" action="/logs">
      <input type="text" name="event" placeholder="event (vd: response_sent)" value="{esc(event or '')}">
      <input type="text" name="correlation_id" placeholder="correlation_id" value="{esc(correlation_id or '')}">
      <input type="text" name="session_id" placeholder="session_id" value="{esc(session_id or '')}">
      <input type="number" name="limit" min="1" max="1000" value="{limit}">
      <button type="submit">Lọc</button>
    </form>
    <div class="wrap">
      <table>
        <thead><tr><th></th>{''.join(f'<th>{f}</th>' for f in LOG_TABLE_FIELDS)}<th>message</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
    <script>
      document.querySelectorAll('.log-row').forEach((row) => {{
        row.addEventListener('click', () => {{
          const detail = document.getElementById(row.dataset.target);
          const btn = row.querySelector('.expand-btn');
          const isHidden = detail.style.display === 'none';
          detail.style.display = isHidden ? 'table-row' : 'none';
          btn.textContent = isHidden ? '▾' : '▸';
        }});
      }});
    </script>
    """
