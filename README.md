# Shipink Python SDK

Python client for the [Shipink API](https://docs.shipink.io/api): orders, rates, shipments and labels, tracking, warehouses and carriers.

- A sync client (`Shipink`) and an asyncio client (`AsyncShipink`) with the same calls.
- Signs in for you, keeps the token and renews it before it expires.
- Fully typed (`py.typed`); requests and answers are plain dicts described by `TypedDict`s.
- One dependency: [httpx](https://www.python-httpx.org/). Needs Python 3.9 or newer.

## Install

```
pip install shipink
```

## Quick start

Build against the **test** environment first ([sign up](https://app.dev.shipink.io/signup)). Real cards do not work there; use the test cards from the docs.

```python
import os

from shipink import Shipink, has_price, requires_card
from shipink.types import Package, ShipmentCreateRequest

shipink = Shipink(os.environ["SHIPINK_USERNAME"], os.environ["SHIPINK_PASSWORD"], environment="test")

# 1. The warehouse you ship from
warehouse = shipink.warehouses.list().items[0]

# 2. The order
order = shipink.orders.create(
    {
        "customer": {
            "name": "Ali Yılmaz",
            "phone": {"main": "905321234567"},
            "email": {"main": "ali@example.com"},
            "address": {
                "street": "Örnek Sokak No:1",
                "city": "Maltepe",
                "state": "İstanbul",
                "zip": "34857",
                "country_code": "TR",
            },
        },
        "items": [{"name": "T-Shirt", "quantity": 2, "price": 299.90}],
        "currency": "TRY",
        "price": 599.80,
    }
)

# 3. Prices
package: Package = {"weight": 1, "weight_unit": "kg", "length": 20, "width": 15, "height": 10, "dimension_unit": "cm"}
rates = shipink.rates.calculate(
    {
        "warehouse_id": warehouse["id"],
        "recipient": [{"city": "Maltepe", "state": "İstanbul", "zip": "34857", "country_code": "TR"}],
        "packages": [package],
    }
)
priced = [rate for rate in rates if has_price(rate)]
if not priced:
    raise SystemExit("No carrier has a price for this route")
rate = min(priced, key=lambda r: r["carrier_service"]["price"])

# 4. The shipment and its label
request: ShipmentCreateRequest = {
    "order_id": order["id"],
    "carrier_service_id": rate["carrier_service"]["id"],
    "carrier_account_id": rate["carrier_account_id"],
    "warehouse_id": warehouse["id"],
    "packages": [package],
}
if requires_card(rate):  # Shipink agreement: paid from your balance / card
    default_card = next(card for card in shipink.cards.list().items if card.get("default"))
    request["card_id"] = default_card["id"]

shipment = shipink.shipments.create(request, label_language="tr")
labels = (shipment.get("document") or {}).get("labels") or []
print("label:", labels[0].get("pdf") if labels else None)

# 5. Tracking
tracking = shipink.trackings.get(shipment["tracking"]["id"])
print(tracking["status"]["code"])  # pending, in-transit, delivered ...
```

Create **one** client and share it (it is thread-safe): that reuses the token and the connections.

Requests and answers are plain dicts with the API's own field names (`order_id`, `country_code`), so the [API docs](https://docs.shipink.io/api) apply as written. Dates are ISO 8601 strings. The types are in `shipink.types`.

## Async

```python
from shipink import AsyncShipink

async with AsyncShipink(username, password, environment="test") as shipink:
    order = await shipink.orders.get("fF3jGNEosBXM")
    async for shipment in shipink.shipments.all():
        ...
```

## What is covered

| Attribute | Methods |
|---|---|
| `orders` | `list`, `all`, `get`, `create`, `update`, `delete` |
| `shipments` | `list`, `all`, `get`, `create`, `delete` (cancel) |
| `rates` | `calculate` |
| `trackings` | `get` |
| `addresses` | `list`, `all`, `get`, `create`, `update`, `delete` |
| `warehouses` | `list`, `all`, `get`, `create`, `update`, `delete` |
| `carriers`, `carrier_services` | `list` |
| `carrier_accounts`, `cards` | `list`, `all` |

## Lists

`list(page=1, limit=10)` returns one `Page` (`items`, `total`, `has_more`); `limit` is at most 100. `all()` fetches the pages as you iterate:

```python
for order in shipink.orders.all():
    ...
```

## Errors

An error answer from the API raises `ShipinkError`:

```python
from shipink import ErrorCode, ShipinkError

try:
    shipink.shipments.create(request)
except ShipinkError as error:
    if error.code == ErrorCode.INVALID_INPUT:
        for detail in error.details:
            print(detail["field"], detail["error"])
        print(error.carrier_error)  # the carrier's own message, when there is one
    else:
        raise
```

- Branch on `code` (`ErrorCode`), not on the message: the message is localized.
- `status` is the HTTP status, `details` the field errors, `body` the start of the raw answer.
- A wrong username or password raises `ShipinkAuthError` (a `ShipinkError`).
- When the time limit runs out you get `ShipinkTimeoutError`.
- Network failures surface as httpx errors (`httpx.TransportError`).

## Creating shipments safely

`shipments.create` waits for the carrier (up to 45 seconds) and is **not idempotent**.

- The SDK repeats it only when the API answers `CARRIER_UNAVAILABLE` or `SHIPMENT_CARRIER_REQUEST_TIMEOUT`. In those cases no shipment was created and any charge was reverted.
- If it ends in a `ShipinkTimeoutError` or a network error, the shipment **may exist**. Look for your order in `shipments.list()` before you send it again, or you may buy a second label.
- Cash on delivery: add `"payment": {"type": "CODCash", "amount": 599.80, "currency": "TRY"}`. Pass `"payment_type": ["CODCash"]` to `rates.calculate` to list only the services that support it.
- Returns: `"direction": "incoming"`.

## Good to know

- Prices exclude VAT. On Shipink agreements `carrier_service["charge"]` (or `charge_try`) is what is debited from your balance.
- A rate price of `0` means "no price for this route", not free. Check `has_price(rate)`.
- `delivery_time` is in hours.
- A label link returns 404 until `is_label_ready(label)`.
- Optional fields may be missing from an answer; read them with `.get()`.

## Options

| Argument | Default | |
|---|---|---|
| `environment` | `"production"` | `"test"` is `https://api.dev.shipink.io` |
| `base_url` | – | Overrides `environment` |
| `timeout` | 30 | Seconds, for connecting and for waiting on the answer |
| `shipment_timeout` | 60 | The same for `shipments.create`; keep it above 45 |
| `max_retries` | 2 | Reads on network / gateway errors, and anything the API marks retryable. `0` turns it off |
| `http_client` | own client | Your `httpx.Client` / `httpx.AsyncClient` (proxy, tracing) |

## Development

```
pip install -e . mypy
python -m unittest discover -s tests
python -m mypy
```

The tests run against httpx's mock transport. They make no calls to Shipink.

## License

[MIT](LICENSE)
