"""HEALTHCHECK: the liveness route only (no token, no data). The Host header is a loopback name, which the backend always answers to."""
import sys
import urllib.request

try:
    with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=4) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception as e:
    print(f"health check failed: {type(e).__name__}", file=sys.stderr)
    sys.exit(1)
