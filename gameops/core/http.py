"""Tiny HTTP helper on urllib: JSON GET/POST with retries and backoff."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Optional

USER_AGENT = "GameOps/0.1 (personal market monitor)"


class HttpError(RuntimeError):
    pass


def request_json(url: str, *, method: str = "GET", payload: Any = None,
                 headers: Optional[dict] = None, timeout: float = 20.0,
                 retries: int = 3) -> Any:
    body = None
    hdrs = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if payload is not None:
        body = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            last = e
            # 429 / 5xx are worth retrying; 4xx (bad key, bad query) are not.
            if e.code != 429 and e.code < 500:
                detail = e.read()[:300].decode(errors="replace")
                raise HttpError(f"{method} {url} -> HTTP {e.code}: {detail}") from e
            wait = float(e.headers.get("Retry-After") or 2 ** attempt * 2)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
            wait = 2 ** attempt
        time.sleep(min(wait, 30))
    raise HttpError(f"{method} {url} failed after {retries} tries: {last}")


def rpc(url: str, method: str, params: list) -> Any:
    """Ethereum-style JSON-RPC call (Ronin, Immutable zkEVM, Ethereum...)."""
    out = request_json(url, method="POST", payload={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if not isinstance(out, dict) or "error" in out:
        raise HttpError(f"RPC {method} error: {out.get('error') if isinstance(out, dict) else out}")
    return out["result"]


def post_form(url: str, fields: dict, auth: tuple[str, str] | None = None, timeout: float = 20.0) -> Any:
    """application/x-www-form-urlencoded POST (OAuth token endpoints), optional HTTP Basic auth."""
    import base64
    import urllib.parse
    hdrs = {"Accept": "application/json", "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded"}
    if auth:
        hdrs["Authorization"] = "Basic " + base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise HttpError(f"POST {url} -> HTTP {e.code}: {e.read()[:200].decode(errors='replace')}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise HttpError(f"POST {url} failed: {e}") from e
