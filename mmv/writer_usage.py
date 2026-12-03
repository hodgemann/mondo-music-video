"""Read-only token telemetry for writer calls (adapted from hellonearthis' 1.8.11 contribution).

The pinned `engine/writer.py` discards the completion's `usage`/`timings`, so this observes the HTTP response while the call runs.
It never changes a request or a response."""
import email.utils
import json
import threading
import time
import urllib.error
import urllib.request

_LOCK = threading.Lock()
WRITER_429_BACKOFF_SECONDS = (60, 120, 240)
WRITER_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
RATE_LIMIT_STATUSES = frozenset({429})


def retryable_statuses(settings) -> frozenset:
    """Statuses an opted-in writer retry may resend. A 429 refuses the request before any work. A gateway error can
    follow a completed, billed call, so it is resent only to a local writer: paid submissions are never retried."""
    return WRITER_RETRYABLE_STATUSES if (settings or {}).get('writer_mode') == 'local' else RATE_LIMIT_STATUSES


def parse_retry_delays(raw, default=WRITER_429_BACKOFF_SECONDS) -> tuple[float, ...]:
    """Parse comma-separated backoff delays (seconds, clamped to [1, 600], max 6 attempts)."""
    if raw is None:
        return tuple(float(x) for x in default)
    if isinstance(raw, str):
        tokens = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        tokens = list(raw)
    else:
        return tuple(float(x) for x in default)
    delays: list[float] = []
    for token in tokens[:6]:
        try:
            val = float(token)
        except (TypeError, ValueError):
            return tuple(float(x) for x in default)
        if val <= 0:
            return tuple(float(x) for x in default)
        delays.append(max(1.0, min(600.0, val)))
    return tuple(delays) if delays else tuple(float(x) for x in default)


def parse_retry_after(header_value, fallback, maximum=300.0, now=None) -> float:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) with fallback and bounds."""
    delay = float(fallback)
    if header_value is not None:
        raw = str(header_value).strip()
        if raw:
            try:
                parsed = float(raw)
                if parsed > 0:
                    delay = parsed
            except ValueError:
                try:
                    dt = email.utils.parsedate_to_datetime(raw)
                    current = time.time() if now is None else float(now)
                    delta = dt.timestamp() - current
                    if delta > 0:
                        delay = delta
                except (TypeError, ValueError, OverflowError):
                    pass
    return max(1.0, min(float(maximum), delay))


def launch_context(settings):
    """Context size from the configured llama-server launch arguments, or None when unknown (API writers)."""
    try:
        args = json.loads(settings.get('writer_launch') or '[]')
        size = next((int(b) for a, b in zip(args, args[1:]) if a in ('-c', '--ctx-size')), 0)
    except (TypeError, ValueError):
        return None
    return size if size >= 512 else None


def usage_line(captured, ctx_size, label=None):
    """The `[tokens]` log line for one completion, or '' when the server reported no usage."""
    usage = captured.get('usage')
    if not isinstance(usage, dict):
        return ''
    prompt, done = usage.get('prompt_tokens', 0), usage.get('completion_tokens', 0)
    total = usage.get('total_tokens', prompt + done)
    speed = (captured.get('timings') or {}).get('predicted_per_second')
    return (f"   [tokens]{f' {label}' if label else ''}: {prompt:,} prompt + {done:,} generated = {total:,} total"
            + (f" — {round(total / ctx_size * 100)}% context used" if ctx_size else '')
            + (f", {speed:.0f} t/s" if speed else ''))


class _Tap:
    """Pass-through response wrapper that records the JSON usage fields it reads."""
    def __init__(self, response, captured):
        self._response, self._captured = response, captured

    def read(self, *args, **kwargs):
        data = self._response.read(*args, **kwargs)
        try:
            body = json.loads(data.decode('utf-8'))
            if isinstance(body, dict):
                self._captured.update(usage=body.get('usage'), timings=body.get('timings'))
        except ValueError:
            pass
        return data

    def __getattr__(self, name):
        return getattr(self._response, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return self._response.__exit__(*exc)


def observe(call, captured):
    """Run `call()` with urlopen tapped into `captured`; the original urlopen is always restored."""
    with _LOCK:
        original = urllib.request.urlopen

        def _tapped_urlopen(*a, **k):
            try:
                return _Tap(original(*a, **k), captured)
            except urllib.error.HTTPError as exc:
                captured['http_status'] = exc.code
                captured['retry_after'] = exc.headers.get('Retry-After') if exc.headers else None
                raise

        urllib.request.urlopen = _tapped_urlopen
        try:
            return call()
        finally:
            urllib.request.urlopen = original
