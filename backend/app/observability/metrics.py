"""Low-cardinality in-process operational metrics in Prometheus text format."""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import Iterable


class MetricsRegistry:
    """Thread-safe counters, gauges, and latency buckets with strictly bounded labels.

    Labels are intentionally restricted to `(method, route_template, status_class)` —
    never user IDs, emails, document IDs, raw paths, or request IDs.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_total: dict[tuple[str, str, str], int] = {}
        self._latency_ms_sum: dict[tuple[str, str], float] = {}
        self._latency_ms_count: dict[tuple[str, str], int] = {}
        self._active_requests = 0
        self._auth_failures_total = 0
        self._rate_limit_hits_total = 0
        self._storage_failures_total = 0
        self._db_ready_gauge = 1
        self._backup_failures_total = 0
        self._backup_last_success_ts = 0.0

    def inc_active(self) -> None:
        with self._lock:
            self._active_requests += 1

    def dec_active(self) -> None:
        with self._lock:
            self._active_requests = max(0, self._active_requests - 1)

    def observe_request(
        self,
        *,
        method: str,
        route: str,
        status_code: int,
        duration_ms: float,
    ) -> None:
        status_class = f"{status_code // 100}xx" if 100 <= status_code <= 599 else "other"
        safe_route = route or "unmatched"
        with self._lock:
            key = (method.upper(), safe_route, status_class)
            self._requests_total[key] = self._requests_total.get(key, 0) + 1
            lkey = (method.upper(), safe_route)
            self._latency_ms_sum[lkey] = self._latency_ms_sum.get(lkey, 0.0) + max(0.0, duration_ms)
            self._latency_ms_count[lkey] = self._latency_ms_count.get(lkey, 0) + 1
            if status_code == 401 and safe_route.startswith("/api/v1/auth/"):
                self._auth_failures_total += 1
            if status_code == 429:
                self._rate_limit_hits_total += 1

    def inc_storage_failure(self) -> None:
        with self._lock:
            self._storage_failures_total += 1

    def set_db_ready(self, ready: bool) -> None:
        with self._lock:
            self._db_ready_gauge = 1 if ready else 0

    def record_backup_success(self, timestamp_epoch: float) -> None:
        with self._lock:
            self._backup_last_success_ts = max(self._backup_last_success_ts, timestamp_epoch)

    def inc_backup_failure(self) -> None:
        with self._lock:
            self._backup_failures_total += 1

    def render_prometheus(self, *, ws_connections: int = 0) -> str:
        # Read persistent backup_status.json when present so timestamps survive restarts.
        last_backup_ts = self._backup_last_success_ts
        backup_failures = self._backup_failures_total
        status_dir = os.environ.get("VAIDH_BACKUP_DIR", "").strip()
        if status_dir:
            status_path = Path(status_dir).expanduser() / "backup_status.json"
            if status_path.is_file():
                try:
                    data = json.loads(status_path.read_text(encoding="utf-8"))
                    persisted_ts = float(data.get("last_success_epoch", 0.0) or 0.0)
                    last_backup_ts = max(last_backup_ts, persisted_ts)
                    backup_failures = max(backup_failures, int(data.get("total_failures", 0) or 0))
                except Exception:
                    pass

        lines: list[str] = [
            "# HELP vaidh_http_requests_total Total HTTP requests by method, route template, and status class.",
            "# TYPE vaidh_http_requests_total counter",
        ]
        with self._lock:
            for (method, route, status_class), count in sorted(self._requests_total.items()):
                lines.append(
                    f'vaidh_http_requests_total{{method="{method}",route="{route}",status_class="{status_class}"}} {count}'
                )
            lines.extend(
                [
                    "# HELP vaidh_http_request_duration_ms_sum Total HTTP request duration in ms.",
                    "# TYPE vaidh_http_request_duration_ms_sum counter",
                ]
            )
            for (method, route), total_ms in sorted(self._latency_ms_sum.items()):
                lines.append(
                    f'vaidh_http_request_duration_ms_sum{{method="{method}",route="{route}"}} {total_ms:.2f}'
                )
            lines.extend(
                [
                    "# HELP vaidh_http_request_duration_ms_count Number of observed HTTP requests.",
                    "# TYPE vaidh_http_request_duration_ms_count counter",
                ]
            )
            for (method, route), count in sorted(self._latency_ms_count.items()):
                lines.append(
                    f'vaidh_http_request_duration_ms_count{{method="{method}",route="{route}"}} {count}'
                )
            lines.extend(
                [
                    "# HELP vaidh_http_active_requests In-flight HTTP requests.",
                    "# TYPE vaidh_http_active_requests gauge",
                    f"vaidh_http_active_requests {self._active_requests}",
                    "# HELP vaidh_auth_failures_total Failed authentication attempts (401 on auth routes).",
                    "# TYPE vaidh_auth_failures_total counter",
                    f"vaidh_auth_failures_total {self._auth_failures_total}",
                    "# HELP vaidh_rate_limit_hits_total Requests rejected with HTTP 429.",
                    "# TYPE vaidh_rate_limit_hits_total counter",
                    f"vaidh_rate_limit_hits_total {self._rate_limit_hits_total}",
                    "# HELP vaidh_storage_failures_total Encrypted storage failure count.",
                    "# TYPE vaidh_storage_failures_total counter",
                    f"vaidh_storage_failures_total {self._storage_failures_total}",
                    "# HELP vaidh_db_ready Database readiness indicator (1=ready, 0=unavailable).",
                    "# TYPE vaidh_db_ready gauge",
                    f"vaidh_db_ready {self._db_ready_gauge}",
                    "# HELP vaidh_ws_active_connections Active in-process WebSocket connections.",
                    "# TYPE vaidh_ws_active_connections gauge",
                    f"vaidh_ws_active_connections {ws_connections}",
                    "# HELP vaidh_backup_failures_total Failed backup operations.",
                    "# TYPE vaidh_backup_failures_total counter",
                    f"vaidh_backup_failures_total {backup_failures}",
                    "# HELP vaidh_backup_last_success_timestamp_seconds Unix timestamp of last verified backup.",
                    "# TYPE vaidh_backup_last_success_timestamp_seconds gauge",
                    f"vaidh_backup_last_success_timestamp_seconds {last_backup_ts:.0f}",
                ]
            )
        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        with self._lock:
            self._requests_total.clear()
            self._latency_ms_sum.clear()
            self._latency_ms_count.clear()
            self._active_requests = 0
            self._auth_failures_total = 0
            self._rate_limit_hits_total = 0
            self._storage_failures_total = 0
            self._db_ready_gauge = 1

    def label_keys(self) -> Iterable[tuple[str, str, str]]:
        with self._lock:
            return list(self._requests_total.keys())


_METRICS = MetricsRegistry()


def get_metrics() -> MetricsRegistry:
    return _METRICS
