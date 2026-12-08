"""The README quick start as a runnable script. Needs a test account:

    SHIPINK_USERNAME=... SHIPINK_PASSWORD=... python examples/quickstart.py
"""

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
