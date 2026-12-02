"""Small Prometheus-format metrics (no client library): counters, gauges and fixed-bucket histograms, served by the API at /metrics.

The agent worker runs each call in its own process, so per-call numbers (turn latency, tool and CRM failures, speech errors) are not
counted in memory: they are saved with the call log (`CallRecord.stats`) and the API turns the last 24 hours of them into gauges.
Metric names are listed in ops/alerts.yml next to the alert rules that use them. Labels are small fixed sets (outcome, kind): never
put a phone number, call id or customer name in a label.
"""
from __future__ import annotations

import threading

LATENCY_BUCKETS = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0)


def _fmt(v: float) -> str:
    return repr(int(v)) if float(v).is_integer() else repr(float(v))


def _labels(names: tuple[str, ...], values: tuple[str, ...], extra: str = "") -> str:
    parts = [f'{n}="{str(v).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"' for n, v in zip(names, values)]
    if extra:
        parts.append(extra)
    return "{" + ",".join(parts) + "}" if parts else ""


class Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._meta: dict[str, tuple[str, str, tuple[str, ...]]] = {}
        self._vals: dict[str, dict[tuple[str, ...], float]] = {}
        self._hist: dict[str, dict[tuple[str, ...], list[float]]] = {}  # per label set: bucket counts..., sum, count
        self._buckets: dict[str, tuple[float, ...]] = {}

    def _register(self, name: str, kind: str, help_: str, labels: tuple[str, ...]) -> None:
        self._meta.setdefault(name, (kind, help_, labels))

    def counter(self, name: str, help_: str, labels: tuple[str, ...] = ()):
        self._register(name, "counter", help_, labels)
        return lambda *lv, n=1: self._add(name, lv, n)

    def gauge(self, name: str, help_: str, labels: tuple[str, ...] = ()):
        self._register(name, "gauge", help_, labels)
        return lambda value, *lv: self._set(name, lv, value)

    def histogram(self, name: str, help_: str, labels: tuple[str, ...] = (), buckets: tuple[float, ...] = LATENCY_BUCKETS):
        self._register(name, "histogram", help_, labels)
        self._buckets[name] = buckets
        return lambda value, *lv: self._observe(name, lv, value)

    def _add(self, name, lv, n):
        with self._lock:
            d = self._vals.setdefault(name, {})
            d[lv] = d.get(lv, 0) + n

    def _set(self, name, lv, value):
        with self._lock:
            self._vals.setdefault(name, {})[lv] = value

    def _observe(self, name, lv, value):
        with self._lock:
            b = self._buckets[name]
            row = self._hist.setdefault(name, {}).setdefault(lv, [0.0] * (len(b) + 2))
            for i, ub in enumerate(b):
                if value <= ub:
                    row[i] += 1
            row[-2] += value
            row[-1] += 1

    def clear_gauge(self, name: str) -> None:
        with self._lock:
            self._vals.pop(name, None)

    def render(self) -> str:
        out = []
        with self._lock:
            for name, (kind, help_, labels) in sorted(self._meta.items()):
                out += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
                if kind == "histogram":
                    b = self._buckets[name]
                    for lv, row in sorted(self._hist.get(name, {}).items()):
                        for i, ub in enumerate(b):
                            out.append(f"{name}_bucket{_labels(labels, lv, f'le=\"{ub}\"')} {_fmt(row[i])}")
                        out.append(f"{name}_bucket{_labels(labels, lv, 'le=\"+Inf\"')} {_fmt(row[-1])}")
                        out.append(f"{name}_sum{_labels(labels, lv)} {_fmt(row[-2])}")
                        out.append(f"{name}_count{_labels(labels, lv)} {_fmt(row[-1])}")
                else:
                    for lv, v in sorted(self._vals.get(name, {}).items()):
                        out.append(f"{name}{_labels(labels, lv)} {_fmt(v)}")
        return "\n".join(out) + "\n"


REGISTRY = Registry()
http_requests_total = REGISTRY.counter("voice_http_requests_total", "Admin API requests by status class", ("status",))
http_seconds = REGISTRY.histogram("voice_http_request_seconds", "Admin API request time")
dial_total = REGISTRY.counter("voice_outbound_dials_total", "Outbound dial results", ("result",))
kill_switch_gauge = REGISTRY.gauge("voice_kill_switch_on", "1 when every new call is routed to humans")
calls_24h = REGISTRY.gauge("voice_calls_24h", "Calls in the last 24 hours by outcome", ("outcome",))
handoff_ratio_24h = REGISTRY.gauge("voice_handoff_ratio_24h", "Share of calls in the last 24 hours that ended in a handoff")
crm_error_ratio_24h = REGISTRY.gauge("voice_crm_error_ratio_24h", "Share of tool calls in the last 24 hours that failed because the CRM was unavailable")
first_audio_p95_24h = REGISTRY.gauge("voice_first_audio_p95_seconds_24h", "95th percentile of caller-stopped-speaking to first agent audio, last 24 hours")
speech_errors_24h = REGISTRY.gauge("voice_speech_errors_24h", "Provider errors in the last 24 hours", ("kind",))
sync_gauge = REGISTRY.gauge("voice_sync_deliveries", "Events for Frappe and Salesforce by sink and status (pending, done, dead)", ("sink", "status"))
otp_sends_gauge = REGISTRY.gauge("voice_otp_sends_1h", "Verification codes texted in the last hour")
otp_limited_gauge = REGISTRY.gauge("voice_otp_limited_1h", "Verification codes refused in the last hour, by which limit stopped them", ("scope",))
retry_queue_gauge = REGISTRY.gauge("voice_retry_queue", "Call logs waiting to reach the CRM, by status", ("status",))


def add_usage(usage: dict, metric) -> None:
    """Adds what one metrics event consumed to the call's totals (model tokens, characters spoken, seconds of speech heard). Unknown events change nothing."""
    kind = getattr(metric, "type", "")
    try:
        if kind == "llm_metrics":
            usage["llm_in"] = usage.get("llm_in", 0) + int(getattr(metric, "prompt_tokens", 0) or 0)
            usage["llm_out"] = usage.get("llm_out", 0) + int(getattr(metric, "completion_tokens", 0) or 0)
        elif kind == "tts_metrics":
            usage["tts_chars"] = usage.get("tts_chars", 0) + int(getattr(metric, "characters_count", 0) or 0)
        elif kind == "stt_metrics":
            usage["stt_s"] = round(usage.get("stt_s", 0.0) + float(getattr(metric, "audio_duration", 0) or 0), 2)
    except (TypeError, ValueError):
        pass


class LatencyTracker:
    """Adds up the three pieces of a turn's delay (end-of-utterance wait, model first token, speech first byte), keyed by speech id,
    and records the total once all three have arrived. Fed from the metrics events of the LiveKit session."""

    def __init__(self, observe, keep: int = 64) -> None:
        self.observe, self.keep, self.parts = observe, keep, {}

    def feed(self, metric) -> None:
        kind = {"eou_metrics": ("eou", "end_of_utterance_delay"), "llm_metrics": ("llm", "ttft"), "tts_metrics": ("tts", "ttfb")}.get(getattr(metric, "type", ""))
        sid = getattr(metric, "speech_id", None)
        if not kind or not sid:
            return
        part, field = kind
        d = self.parts.setdefault(sid, {})
        d.setdefault(part, float(getattr(metric, field) or 0))
        if len(d) == 3:
            self.observe(sum(d.values()))
            del self.parts[sid]
        while len(self.parts) > self.keep:  # a turn that never completed (interrupted) must not pile up
            self.parts.pop(next(iter(self.parts)))
