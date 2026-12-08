from __future__ import annotations

import threading
import time
from types import TracebackType
from typing import Any, Callable, Iterator, List, Mapping, Optional, Tuple, Type
from urllib.parse import quote

import httpx

from . import _core
from .errors import ShipinkAuthError, ShipinkError, ShipinkTimeoutError
from .types import (
    AddressBookEntry,
    AddressBookRequest,
    Card,
    Carrier,
    CarrierAccount,
    CarrierService,
    Order,
    OrderCreateRequest,
    OrderUpdateRequest,
    Page,
    Rate,
    RateRequest,
    Shipment,
    ShipmentCreateRequest,
    Tracking,
    Warehouse,
    WarehouseRequest,
)

Filters = Optional[Mapping[str, Optional[str]]]


class _Transport:
    """Sends requests: token, time limit, retries, and turning answers into data or errors."""

    def __init__(
        self,
        config: _core.Config,
        http: httpx.Client,
        now: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self.config = config
        self._http = http
        self._now = now
        self._sleep = sleep
        self._state = _core.TokenState()
        self._lock = threading.Lock()

    # ─── Token ───────────────────────────────────────────────────────────────

    def _token(self) -> str:
        """Logs in once, keeps the token, and renews it shortly before it expires.

        Threads that arrive during a renewal wait for it instead of starting their own.
        """
        state = self._state
        if state.valid(self._now()):
            return state.access  # type: ignore[return-value]

        with self._lock:
            state = self._state
            if state.valid(self._now()):
                return state.access  # type: ignore[return-value]

            token = None
            if state.refresh:
                try:
                    token = self._request_token({"refresh_token": state.refresh})
                except ShipinkAuthError:
                    # The refresh token expired too: full login, and do not offer it again.
                    self._state = _core.TokenState()
            if token is None:
                token = self._request_token({"username": self.config.username, "password": self.config.password})

            self._state = _core.new_token_state(token, self._now())
            return self._state.access  # type: ignore[return-value]

    def _invalidate(self, token: str) -> None:
        with self._lock:
            if self._state.access == token:
                self._state = self._state.without_access()

    def _request_token(self, payload: Mapping[str, str]) -> Mapping[str, Any]:
        status, content = self._raw("POST", "/token", None, _core.encode(payload), self.config.timeout, None)
        return _core.read_token(status, content)

    # ─── Requests ────────────────────────────────────────────────────────────

    def _raw(
        self,
        method: str,
        path: str,
        token: Optional[str],
        content: Optional[bytes],
        timeout: float,
        language: Optional[str],
    ) -> Tuple[int, bytes]:
        try:
            response = self._http.request(
                method,
                self.config.base_url + path,
                headers=_core.headers(token, content is not None, language),
                content=content,
                timeout=timeout,
            )
        except httpx.TimeoutException as error:
            raise ShipinkTimeoutError(method, path, timeout) from error
        return response.status_code, response.content

    def send(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        timeout: Optional[float] = None,
        language: Optional[str] = None,
    ) -> Tuple[Any, Optional[int]]:
        content = _core.encode(body)
        timeout = timeout or self.config.timeout
        is_read = method == "GET"
        reauthenticated = False
        attempt = 0

        while True:
            token = self._token()
            try:
                status, answer = self._raw(method, path, token, content, timeout, language)
            except httpx.TransportError:
                # A read that failed on the network is always safe to repeat. (A timeout is not
                # repeated: it was turned into ShipinkTimeoutError above.)
                if not (is_read and attempt < self.config.max_retries):
                    raise
                self._sleep(_core.backoff(attempt))
                attempt += 1
                continue

            if status == 401 and not reauthenticated:
                # The token was rejected before its time: get a new one and try once more.
                reauthenticated = True
                self._invalidate(token)
                continue

            try:
                return _core.decode(status, answer)
            except ShipinkError as error:
                retry = error.retryable or (is_read and _core.is_gateway_error(status))
                if not (retry and attempt < self.config.max_retries):
                    raise
            self._sleep(_core.backoff(attempt))
            attempt += 1

    # ─── What the resources call ─────────────────────────────────────────────

    def one(self, method: str, path: str, body: Any = None, **options: Any) -> Any:
        data, _ = self.send(method, path, body, **options)
        return _core.require(data, path)

    def many(self, method: str, path: str, body: Any = None) -> List[Any]:
        data, _ = self.send(method, path, body)
        return data if isinstance(data, list) else []

    def remove(self, path: str) -> None:
        self.send("DELETE", path)

    def page(self, path: str, page: int, limit: int, filters: Filters = None) -> Page[Any]:
        data, total = self.send("GET", _core.page_path(path, page, limit, filters))
        return _core.make_page(data, total, page, limit)

    def all(self, path: str, filters: Filters = None) -> Iterator[Any]:
        number = 1
        while True:
            result = self.page(path, number, 100, filters)
            yield from result.items
            if not result.has_more:
                return
            number += 1


class Orders:
    """Orders. An order must exist before a shipment can be created for it."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(self, *, page: int = 1, limit: int = 10) -> Page[Order]:
        """One page of orders. ``limit`` is at most 100."""
        return self._t.page("/orders", page, limit)

    def all(self) -> Iterator[Order]:
        """Every order, fetched page by page as you iterate."""
        return self._t.all("/orders")

    def get(self, order_id: str) -> Order:
        return self._t.one("GET", _core.path_id("/orders", order_id))  # type: ignore[no-any-return]

    def create(self, order: OrderCreateRequest) -> Order:
        return self._t.one("POST", "/orders", order)  # type: ignore[no-any-return]

    def update(self, order_id: str, changes: OrderUpdateRequest) -> Order:
        return self._t.one("PUT", _core.path_id("/orders", order_id), changes)  # type: ignore[no-any-return]

    def delete(self, order_id: str) -> None:
        self._t.remove(_core.path_id("/orders", order_id))


class Shipments:
    """Shipments and their labels."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(self, *, page: int = 1, limit: int = 10) -> Page[Shipment]:
        """One page of shipments. ``limit`` is at most 100."""
        return self._t.page("/shipments", page, limit)

    def all(self) -> Iterator[Shipment]:
        """Every shipment, fetched page by page as you iterate."""
        return self._t.all("/shipments")

    def get(self, shipment_id: str) -> Shipment:
        return self._t.one("GET", _core.path_id("/shipments", shipment_id))  # type: ignore[no-any-return]

    def create(self, shipment: ShipmentCreateRequest, *, label_language: Optional[str] = None) -> Shipment:
        """Creates a shipment and its label. It waits for the carrier and can take up to 45 seconds.

        It is not idempotent. It is repeated automatically only when the API says no shipment was
        created (``ShipinkError.retryable``). If it ends in a ``ShipinkTimeoutError`` or a network
        error, the shipment may exist: look for your order in ``list()`` before sending it again,
        or you may buy a second label.

        :param label_language: language of the label, ``"tr"`` or ``"en"``.
        """
        return self._t.one(  # type: ignore[no-any-return]
            "POST", "/shipments", shipment, timeout=self._t.config.shipment_timeout, language=label_language
        )

    def delete(self, shipment_id: str) -> None:
        """Cancels a shipment.

        Only pending or cancelled shipments can be deleted; one that was handed to the carrier or
        delivered answers ``INVALID_INPUT``.
        """
        self._t.remove(_core.path_id("/shipments", shipment_id))


class Rates:
    """Shipping prices."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def calculate(self, request: RateRequest) -> List[Rate]:
        """Prices from the carriers available for these packages and this recipient.

        Prices exclude VAT, and a price of 0 means "no price for this route" (see ``has_price``).
        """
        return self._t.many("POST", "/rates", request)


class Trackings:
    """Delivery status."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def get(self, tracking_number: str) -> Tracking:
        """:param tracking_number: ``shipment["tracking"]["id"]``"""
        return self._t.one("GET", _core.path_id("/trackings", tracking_number))  # type: ignore[no-any-return]


class Addresses:
    """The address book: saved customer and recipient addresses."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(
        self,
        *,
        page: int = 1,
        limit: int = 10,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        email: Optional[str] = None,
    ) -> Page[AddressBookEntry]:
        """One page of the address book, optionally filtered by name, main phone or main e-mail."""
        return self._t.page("/addresses", page, limit, {"name": name, "phone": phone, "email": email})

    def all(
        self, *, name: Optional[str] = None, phone: Optional[str] = None, email: Optional[str] = None
    ) -> Iterator[AddressBookEntry]:
        """Every matching entry, fetched page by page as you iterate."""
        return self._t.all("/addresses", {"name": name, "phone": phone, "email": email})

    def get(self, address_id: str) -> AddressBookEntry:
        return self._t.one("GET", _core.path_id("/addresses", address_id))  # type: ignore[no-any-return]

    def create(self, entry: AddressBookRequest) -> AddressBookEntry:
        return self._t.one("POST", "/addresses", entry)  # type: ignore[no-any-return]

    def update(self, address_id: str, changes: AddressBookRequest) -> AddressBookEntry:
        """Only the fields you send are changed."""
        return self._t.one("PUT", _core.path_id("/addresses", address_id), changes)  # type: ignore[no-any-return]

    def delete(self, address_id: str) -> None:
        self._t.remove(_core.path_id("/addresses", address_id))


class Warehouses:
    """Warehouses: the addresses you ship from."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(self, *, page: int = 1, limit: int = 10) -> Page[Warehouse]:
        """One page of warehouses. ``limit`` is at most 100."""
        return self._t.page("/warehouses", page, limit)

    def all(self) -> Iterator[Warehouse]:
        """Every warehouse, fetched page by page as you iterate."""
        return self._t.all("/warehouses")

    def get(self, warehouse_id: str) -> Warehouse:
        return self._t.one("GET", _core.path_id("/warehouses", warehouse_id))  # type: ignore[no-any-return]

    def create(self, warehouse: WarehouseRequest) -> Warehouse:
        return self._t.one("POST", "/warehouses", warehouse)  # type: ignore[no-any-return]

    def update(self, warehouse_id: str, changes: WarehouseRequest) -> Warehouse:
        return self._t.one("PUT", _core.path_id("/warehouses", warehouse_id), changes)  # type: ignore[no-any-return]

    def delete(self, warehouse_id: str) -> None:
        self._t.remove(_core.path_id("/warehouses", warehouse_id))


class Carriers:
    """Carriers available in Shipink."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(self) -> List[Carrier]:
        return self._t.many("GET", "/carriers")


class CarrierServices:
    """Services the carriers offer."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(self, *, carrier_id: Optional[str] = None) -> List[CarrierService]:
        """:param carrier_id: only this carrier's services, e.g. ``"sendeo"``."""
        path = "/carrier-services"
        if carrier_id:
            path += "?carrier_id=" + quote(carrier_id, safe="")
        return self._t.many("GET", path)


class CarrierAccounts:
    """Carrier accounts linked to your Shipink account."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(self, *, page: int = 1, limit: int = 10) -> Page[CarrierAccount]:
        """One page of carrier accounts. ``limit`` is at most 100."""
        return self._t.page("/carrier-accounts", page, limit)

    def all(self) -> Iterator[CarrierAccount]:
        """Every carrier account, fetched page by page as you iterate."""
        return self._t.all("/carrier-accounts")


class Cards:
    """Payment cards. A card id is needed to create shipments on Shipink agreements."""

    def __init__(self, transport: _Transport) -> None:
        self._t = transport

    def list(self, *, page: int = 1, limit: int = 10) -> Page[Card]:
        """One page of cards. ``limit`` is at most 100."""
        return self._t.page("/cards", page, limit)

    def all(self) -> Iterator[Card]:
        """Every card, fetched page by page as you iterate."""
        return self._t.all("/cards")


class Shipink:
    """Client for the Shipink API.

    It signs in on first use, keeps the token and renews it before it expires. It is thread-safe:
    create one and share it for the life of the application. ::

        shipink = Shipink("user@example.com", "password", environment="test")
        order = shipink.orders.create({...})

    :param username: Shipink panel login (e-mail).
    :param password: Shipink panel password.
    :param environment: ``"production"`` (default) or ``"test"`` (https://api.dev.shipink.io).
    :param base_url: overrides the API address of ``environment``.
    :param timeout: time limit in seconds for connecting and for waiting on the answer. Default 30.
    :param shipment_timeout: the same for creating a shipment. The API waits for the carrier for up
        to 45 seconds, so keep it above that. Default 60.
    :param max_retries: how many times a request is repeated when that is safe: reads that fail on
        the network or at the gateway, and any request the API answers with a retryable code.
        Default 2; 0 turns it off.
    :param http_client: your own ``httpx.Client`` (proxy, tracing). It is not closed with this client.
    """

    def __init__(
        self,
        username: str,
        password: str,
        *,
        environment: str = "production",
        base_url: Optional[str] = None,
        timeout: float = 30.0,
        shipment_timeout: float = 60.0,
        max_retries: int = 2,
        http_client: Optional[httpx.Client] = None,
        _now: Callable[[], float] = time.monotonic,
        _sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        config = _core.make_config(username, password, environment, base_url, timeout, shipment_timeout, max_retries)
        self._owned = http_client is None
        self._http = http_client or httpx.Client()
        transport = _Transport(config, self._http, _now, _sleep)

        self.orders = Orders(transport)
        self.shipments = Shipments(transport)
        self.rates = Rates(transport)
        self.trackings = Trackings(transport)
        #: The address book.
        self.addresses = Addresses(transport)
        self.warehouses = Warehouses(transport)
        self.carriers = Carriers(transport)
        self.carrier_services = CarrierServices(transport)
        self.carrier_accounts = CarrierAccounts(transport)
        self.cards = Cards(transport)

    def close(self) -> None:
        """Closes the connections. Not needed when you passed your own ``http_client``."""
        if self._owned:
            self._http.close()

    def __enter__(self) -> "Shipink":
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        self.close()
