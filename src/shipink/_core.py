"""What the sync and the async client share: everything except the actual I/O."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import quote, urlencode

from .errors import ShipinkAuthError, ShipinkError
from .types import Page, T

VERSION = "0.1.0"

_ENVIRONMENTS = {
    "production": "https://api.shipink.io",
    "test": "https://api.dev.shipink.io",
}


@dataclass(frozen=True)
class Config:
    base_url: str
    username: str
    password: str
    timeout: float
    shipment_timeout: float
    max_retries: int


def make_config(
    username: str,
    password: str,
    environment: str,
    base_url: Optional[str],
    timeout: float,
    shipment_timeout: float,
    max_retries: int,
) -> Config:
    if not username or not password:
        raise ValueError("Shipink: username and password are required.")
    if environment not in _ENVIRONMENTS:
        raise ValueError("Shipink: environment must be 'production' or 'test'.")
    if timeout <= 0 or shipment_timeout <= 0:
        raise ValueError("Shipink: timeouts must be positive.")
    if max_retries < 0:
        raise ValueError("Shipink: max_retries cannot be negative.")
    return Config(
        base_url=(base_url or _ENVIRONMENTS[environment]).rstrip("/"),
        username=username,
        password=password,
        timeout=timeout,
        shipment_timeout=shipment_timeout,
        max_retries=max_retries,
    )


@dataclass(frozen=True)
class TokenState:
    """Replaced as a whole, so readers never see a half-updated token."""

    access: Optional[str] = None
    refresh: Optional[str] = None
    expires_at: float = 0.0

    def valid(self, now: float) -> bool:
        return self.access is not None and now < self.expires_at

    def without_access(self) -> "TokenState":
        return TokenState(None, self.refresh, 0.0)


def new_token_state(token: Mapping[str, Any], now: float) -> TokenState:
    lifetime = token.get("expires_in") or 0
    if not isinstance(lifetime, (int, float)) or lifetime <= 0:
        lifetime = 300
    margin = min(60, lifetime / 2)  # renew a little early
    return TokenState(token["access_token"], token.get("refresh_token"), now + lifetime - margin)


def headers(token: Optional[str], has_body: bool, language: Optional[str]) -> Dict[str, str]:
    result = {"Accept": "application/json", "User-Agent": f"shipink-python/{VERSION}"}
    if has_body:
        result["Content-Type"] = "application/json"
    if token:
        result["Authorization"] = f"Bearer {token}"
    if language:
        result["X-Language"] = language
    return result


def encode(body: Any) -> Optional[bytes]:
    if body is None:
        return None
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _parse(content: bytes) -> Any:
    if not content:
        return None
    try:
        return json.loads(content)
    except ValueError:
        return None  # gateway error pages are not JSON


def _is_envelope(value: Any) -> bool:
    return isinstance(value, dict) and ("success" in value or "meta" in value or "data" in value)


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _snippet(content: bytes) -> Optional[str]:
    return content[:2048].decode("utf-8", "replace") if content else None


def decode(status: int, content: bytes) -> Tuple[Any, Optional[int]]:
    """Turns an answer into ``(data, total)`` or raises :class:`ShipinkError`.

    Answers are wrapped as ``{success, meta, data}``. The docs show some of them unwrapped,
    so a body that is not a wrapper is the data itself.
    """
    parsed = _parse(content)
    wrapped = _is_envelope(parsed)
    if 200 <= status < 300 and not (wrapped and parsed.get("success") is False):
        if parsed is None and content.strip() not in (b"", b"null"):
            # A proxy's HTML page with a 200, for example.
            raise ShipinkError(
                status, None, "Shipink answered with something that is not JSON.", None, _snippet(content)
            )
        if wrapped:
            meta = parsed.get("meta")
            total = meta.get("total") if isinstance(meta, dict) else None
            return parsed.get("data"), total if isinstance(total, int) else None
        return parsed, None

    body = _dict(parsed)
    meta = _dict(body.get("meta"))
    details = meta.get("details")
    raise ShipinkError(
        status,
        meta.get("code") or body.get("error"),
        meta.get("message")
        or body.get("message")
        or body.get("error_description")
        or f"Shipink request failed with HTTP {status}.",
        details if isinstance(details, list) else None,
        _snippet(content),
    )


def read_token(status: int, content: bytes) -> Dict[str, Any]:
    body = _dict(_parse(content))
    token = _dict(body.get("data")) or body
    if 200 <= status < 300 and token.get("access_token"):
        return token

    # /token speaks OAuth: {"error": "invalid_grant", "error_description": "..."}.
    meta = _dict(body.get("meta"))
    # Only these say the credentials were turned down. A 5xx or 429 says nothing about them.
    error = ShipinkAuthError if status in (400, 401, 403) else ShipinkError
    raise error(
        status,
        body.get("error") or meta.get("code"),
        body.get("error_description")
        or meta.get("message")
        or body.get("message")
        or f"Shipink login failed with HTTP {status}.",
        body=_snippet(content),
    )


def backoff(attempt: int) -> float:
    return float(2**attempt)  # 1 s, 2 s, ...


def is_gateway_error(status: int) -> bool:
    return status in (502, 503, 504)


def path_id(path: str, value: str) -> str:
    if not value:
        raise ValueError(f"Shipink: an id is required for {path}.")
    return f"{path}/{quote(str(value), safe='')}"


def page_path(path: str, page: int, limit: int, filters: Optional[Mapping[str, Optional[str]]]) -> str:
    if page < 1:
        raise ValueError("Shipink: pages start at 1.")
    if not 1 <= limit <= 100:
        raise ValueError("Shipink: limit must be between 1 and 100.")
    query: Dict[str, Any] = {"page": page, "limit": limit}
    if filters:
        query.update({key: value for key, value in filters.items() if value})
    return f"{path}?{urlencode(query)}"


def make_page(data: Any, total: Optional[int], page: int, limit: int) -> "Page[T]":
    items: List[T] = data if isinstance(data, list) else []
    if total is not None:
        has_more = bool(items) and page * limit < total
    else:
        has_more = len(items) >= limit
    return Page(items=items, total=total, page=page, limit=limit, has_more=has_more)


def require(data: Any, path: str) -> Any:
    if data is None:
        raise ShipinkError(200, None, f"Shipink answered {path} without data.")
    return data
