from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_CONFIG_PATH = REPO_ROOT / "config" / "dashboard.yaml"
SLO_CONFIG_PATH = REPO_ROOT / "config" / "slo.yaml"
LOGS_PATH = REPO_ROOT / "data" / "logs.jsonl"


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


def render_dashboard_html() -> str:
    config = _load_yaml(DASHBOARD_CONFIG_PATH)["dashboard"]
    slo = _load_yaml(SLO_CONFIG_PATH) if SLO_CONFIG_PATH.exists() else {}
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
    </style>
    <h1>{config['title']}</h1>
    <div class="meta">Time range: {window_minutes} phút gần nhất | Refresh: {config['refresh_seconds']}s | Generated: {generated_at} | Nguồn: data/logs.jsonl</div>
    <div class="grid">
      {''.join(panel_cards)}
      {slo_summary}
    </div>
    """
