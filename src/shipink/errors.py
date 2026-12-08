from __future__ import annotations

from typing import List, Optional

from .types import ErrorDetail


class ErrorCode:
    """Error codes the API documents in ``meta.code``."""

    INVALID_INPUT = "INVALID_INPUT"
    NOT_FOUND = "NOT_FOUND"
    #: One of your own carrier accounts has wrong credentials; the message names the carrier.
    CREDENTIALS_INVALID = "CREDENTIALS_INVALID"
    #: The carrier is unreachable. No shipment was created and any charge was reverted.
    CARRIER_UNAVAILABLE = "CARRIER_UNAVAILABLE"
    #: The carrier did not answer in time. No shipment was created and any charge was reverted.
    CARRIER_REQUEST_TIMEOUT = "SHIPMENT_CARRIER_REQUEST_TIMEOUT"


class ShipinkError(Exception):
    """The API answered with an error.

    Branch on ``code`` (see :class:`ErrorCode`), not on ``message``: the message is localized.
    """

    def __init__(
        self,
        status: int,
        code: Optional[str],
        message: str,
        details: Optional[List[ErrorDetail]] = None,
        body: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        #: HTTP status of the answer.
        self.status = status
        #: Stable, machine-readable code. ``None`` when the answer carried none.
        self.code = code
        self.message = message
        #: Field-level errors: ``[{"field": ..., "error": ...}]``.
        self.details: List[ErrorDetail] = details or []
        #: Start of the raw answer, for diagnostics.
        self.body = body

    @property
    def retryable(self) -> bool:
        """True when the API says nothing happened and the same request can be sent again."""
        return self.code in (ErrorCode.CARRIER_UNAVAILABLE, ErrorCode.CARRIER_REQUEST_TIMEOUT)

    @property
    def carrier_error(self) -> Optional[str]:
        """The carrier's own message, when the error came from the carrier. Worth showing to the user."""
        for detail in self.details:
            if detail.get("field") == "carrier_error":
                return detail.get("error")
        return None


class ShipinkAuthError(ShipinkError):
    """Signing in failed: wrong username or password, or the account cannot sign in."""


class ShipinkTimeoutError(Exception):
    """The time limit ran out.

    The request is never repeated automatically, because it may have been processed:
    check before sending it again.
    """

    def __init__(self, method: str, path: str, timeout: float) -> None:
        super().__init__(
            f"Shipink did not answer {method} {path} within {timeout:g} seconds. "
            "The request may still have been processed; check before sending it again."
        )
        self.method = method
        self.path = path
        self.timeout = timeout
