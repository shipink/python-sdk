"""Types for requests and answers.

They are ``TypedDict``s that mirror the API's JSON: plain dicts with the API's own field names,
dates as ISO 8601 strings. Nothing is converted at run time; the types are there for your editor
and type checker.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Generic, List, Literal, Optional, TypedDict, TypeVar

T = TypeVar("T")

#: ``Sender`` (default), ``Recipient``, or cash on delivery collected in cash / by card.
PaymentType = Literal["Sender", "Recipient", "CODCash", "CODCredit"]
#: ``outgoing``: standard delivery. ``incoming``: return shipment.
Direction = Literal["outgoing", "incoming"]
#: ``DDP``: the sender pays duties and taxes. ``DAP``: the recipient pays them.
Incoterm = Literal["DDP", "DAP"]


class TrackingStatusCode:
    """Values of a tracking status ``code``."""

    PENDING = "pending"  #: created, not yet handed to the carrier
    IN_TRANSIT = "in-transit"
    IN_DELIVERY = "in-delivery"  #: out for delivery
    DELAYED = "delayed"  #: an attempt failed or it waits at a branch; delivery continues
    DELIVERED = "delivered"
    UNDELIVERED = "undelivered"  #: lost or cannot be delivered to either party (final)
    RETURNED = "returned"
    CANCELED = "canceled"
    UNKNOWN = "unknown"  #: carrier status not yet mapped


@dataclass(frozen=True)
class Page(Generic[T]):
    """One page of a list."""

    items: List[T]
    #: Items across all pages, when the API reports it.
    total: Optional[int]
    page: int
    limit: int
    #: Whether another page follows.
    has_more: bool


class ErrorDetail(TypedDict, total=False):
    #: The field that failed, or ``carrier_error`` for a message that comes from the carrier.
    field: str
    error: str


# ─── Common ──────────────────────────────────────────────────────────────────


class Address(TypedDict, total=False):
    street: str
    city: str  #: district, e.g. Maltepe
    city_code: str
    state: str  #: province, e.g. İstanbul
    state_code: str
    zip: str
    country: str
    country_code: str  #: ISO 3166-1 alpha-2, e.g. TR
    tax_id: str
    external_id: Optional[str]
    status: str  #: address validation status


class Email(TypedDict, total=False):
    main: str
    work: str


class Phone(TypedDict, total=False):
    main: str  #: with country code, e.g. 905321234567
    work: str
    cell: str
    code: str


class Dimensions(TypedDict, total=False):
    length: float
    width: float
    height: float


class _PackageRequired(TypedDict):
    weight: float
    weight_unit: Literal["kg", "lb"]


class Package(_PackageRequired, total=False):
    """One parcel. Send the dimensions too: volumetric weight usually decides the price."""

    length: float
    width: float
    height: float
    dimension_unit: Literal["cm", "in"]


class PaymentTypeSupport(TypedDict, total=False):
    sender: bool
    recipient: bool
    cod_cash: bool
    cod_credit: bool


# ─── Orders ──────────────────────────────────────────────────────────────────


class SalesChannel(TypedDict, total=False):
    id: str  #: sales channel the order comes from, e.g. shopify
    account_id: str  #: your sales channel account the order belongs to
    order_id: str
    order_number: str
    delivery_option: str
    name: str
    url: str
    logo: str
    mark_as_paid: bool
    brand_color: str
    updated_at: str
    use_carrier_tracking_page: bool
    use_carrier_shipment_id: bool
    use_carrier_shipment_id_locked: bool
    is_marketplace: bool


class _CustomerRequired(TypedDict):
    name: str
    address: Address


class Customer(_CustomerRequired, total=False):
    id: str
    company: str
    tax_id: str
    tax_office: str
    email: Email
    phone: Phone


class _OrderItemRequired(TypedDict):
    name: str
    quantity: int
    price: float  #: unit price


class OrderItem(_OrderItemRequired, total=False):
    id: str
    sales_channel_item_id: str
    sales_channel_product_id: str
    sales_channel_product_variant_id: str
    external_id: Optional[str]
    category: str
    total: float
    hs_code: str  #: customs tariff number
    origin: str  #: country of origin code
    sku: str
    image: str
    weight: float
    dimensions: Dimensions
    status: str
    discount: float
    tax: float
    tax_rate: float


class OrderPayment(TypedDict, total=False):
    method: str  #: credit-card, bank-transfer or cash-on-delivery
    status: str  #: pending, completed or unknown
    type: str  #: cash on delivery only: cash or credit-card


class OrderBilling(TypedDict, total=False):
    id: str
    name: str
    surname: str
    company: str
    email: str
    phone: str
    tax_id: str
    sub_total: float
    shipping: float  #: shipping fee, excluding VAT
    shipping_tax_rate: int  #: VAT rate (%) for ``shipping``; 20 when omitted
    tax: float
    discount: float
    total: float
    currency: str
    external_id: Optional[str]
    address: Address
    invoice_status: str


class _OrderCreateRequired(TypedDict):
    customer: Customer
    items: List[OrderItem]
    currency: str  #: e.g. TRY
    price: float


class OrderCreateRequest(_OrderCreateRequired, total=False):
    sales_channel: SalesChannel
    note: str
    language: str
    payment: OrderPayment
    billing: OrderBilling
    placed_at: str  #: ISO 8601


class OrderUpdateRequest(TypedDict, total=False):
    customer: Customer
    items: List[OrderItem]
    note: str
    currency: str
    price: float


class Order(TypedDict, total=False):
    id: str
    user_id: str
    status: str
    sales_channel: SalesChannel
    customer: Customer
    items: List[OrderItem]
    note: str
    language: str
    currency: str
    price: float
    payment: OrderPayment
    billing: OrderBilling
    placed_at: str
    shipments: List[Any]  #: the docs leave the shape open
    activities: List[Any]
    created_at: str
    updated_at: str
    deleted_at: Optional[str]


# ─── Shipments ───────────────────────────────────────────────────────────────


class SalesInvoice(TypedDict, total=False):
    id: str
    no: str
    date: str  #: ISO 8601
    url: str


class ShipmentCarrierSettings(TypedDict, total=False):
    system_account: bool
    denominator: float
    is_marketplace: bool
    label_id_range: str
    label_support: bool
    return_support: bool
    payment_type: PaymentTypeSupport


class ShipmentCarrier(TypedDict, total=False):
    """Carrier-side identifiers and settings of a shipment."""

    shipment_id: str  #: the carrier's own number
    tracking_url: str
    invoice_id: str
    waybill_id: str
    carrier_id: str
    carrier_service_id: str
    carrier_account_id: str
    shipment_type: str
    language: str
    settings: ShipmentCarrierSettings


class ShipmentParty(TypedDict, total=False):
    """Sender or recipient of a shipment."""

    id: str
    name: str
    tax_id: str
    tax_office: str
    company: str
    email: Email
    phone: Phone
    address: Address
    return_address: Address


class ShipmentItem(TypedDict, total=False):
    id: str
    name: str
    category: str
    quantity: int
    unit_price: float
    origin: str
    hs_code: str
    sku: str
    weight: float
    dimensions: Dimensions


class ShipmentTracking(TypedDict, total=False):
    id: str  #: tracking number: pass it to ``trackings.get``
    url: str
    estimated_delivery_at: Optional[str]
    updated_at: str
    status: str  #: see :class:`TrackingStatusCode`


class ShipmentRate(TypedDict, total=False):
    estimated_price: float  #: excluding VAT
    estimated_weight: float
    estimated_at: str
    actual_price: float  #: what the carrier reported, excluding VAT
    actual_weight: float
    heavy_load_fee: float  #: surcharge, excluding VAT; Shipink agreements only


class ShipmentExtras(TypedDict, total=False):
    signature_confirmation: str
    just_document: bool
    address_validation: bool
    night_delivery: bool
    saturday_delivery: bool
    has_alcohol: bool
    carbon_neutral: bool


class ShipmentLabel(TypedDict, total=False):
    id: str
    process: str  #: ``ready`` once the label can be downloaded
    ready_at: str
    pdf: str  #: download link; returns 404 until ``process`` is ``ready``
    png: str
    zpl: str


class DocumentLink(TypedDict, total=False):
    url: str


class ShipmentDocument(TypedDict, total=False):
    labels: List[ShipmentLabel]
    customs_declaration: DocumentLink
    sales_invoice: SalesInvoice
    proforma: Any
    etgb_form: DocumentLink  #: ETGB information form; exports from Turkey only


class ShipmentPayment(TypedDict, total=False):
    """Who pays, or what is collected on delivery. Set it on a shipment to make it cash on delivery."""

    currency: str  #: defaults to the order currency
    amount: float  #: amount to collect from the recipient
    type: PaymentType


class _ShipmentCreateRequired(TypedDict):
    order_id: str
    carrier_service_id: str  #: ``carrier_service.id`` of the chosen rate
    carrier_account_id: str  #: ``carrier_account_id`` of the chosen rate
    warehouse_id: str
    packages: List[Package]


class ShipmentCreateRequest(_ShipmentCreateRequired, total=False):
    direction: Direction  #: ``outgoing`` when omitted
    card_id: str  #: required on Shipink agreements (rate provider ``shipink``)
    payment: ShipmentPayment  #: set for cash on delivery
    incoterm: Incoterm  #: international shipments only
    sales_invoice: SalesInvoice
    create_invoice: bool
    extras: ShipmentExtras


class Shipment(TypedDict, total=False):
    # The answer also has an "async" flag; it cannot be declared here because it is a Python keyword.
    id: str
    user_id: str
    order_id: str
    carrier: ShipmentCarrier
    content: str
    language: str
    note: str
    packages: List[Package]
    sender: ShipmentParty
    recipient: ShipmentParty
    items: List[ShipmentItem]
    payment: ShipmentPayment
    customs: Dict[str, Any]  #: ``incoterm`` and other customs fields
    extras: ShipmentExtras
    document: ShipmentDocument
    tracking: ShipmentTracking
    rate: ShipmentRate
    direction: Direction
    source: str
    create_invoice: bool
    shipped_at: Optional[str]
    delivered_at: Optional[str]
    created_at: str
    updated_at: str
    deleted_at: Optional[str]


# ─── Rates ───────────────────────────────────────────────────────────────────


class _RateRecipientRequired(TypedDict):
    country_code: str


class RateRecipient(_RateRecipientRequired, total=False):
    city: str
    state: str
    state_code: str
    zip: str


class _RateRequestRequired(TypedDict):
    packages: List[Package]
    recipient: List[RateRecipient]  #: the API takes a list; put one recipient in it
    warehouse_id: str


class RateRequest(_RateRequestRequired, total=False):
    #: Only list services that support these payment types. Use CODCash / CODCredit to find
    #: cash-on-delivery services.
    payment_type: List[PaymentType]
    is_return: bool
    incoterm: Incoterm  #: international shipments only
    sales_channel_account_id: str  #: for marketplace orders (e.g. Trendyol)


class RateCarrierService(TypedDict, total=False):
    id: str  #: pass as ``carrier_service_id`` when creating the shipment
    name: str
    price: float  #: excluding VAT; 0 means "no price for this route"
    currency: str
    delivery_time: int  #: hours
    provider: str  #: ``shipink`` (charged to your balance) or ``user`` (your own contract)
    is_marketplace: bool
    price_try: float  #: ``price`` in TRY, for USD/EUR-priced Shipink agreements
    charge: float  #: debited from your Shipink balance; Shipink agreements only
    charge_try: float  #: ``charge`` in TRY, for USD/EUR-priced Shipink agreements


class Rate(TypedDict, total=False):
    id: str
    carrier_id: str
    carrier_account_id: str  #: pass as ``carrier_account_id`` when creating the shipment
    carrier_service: RateCarrierService
    cheapest: bool
    fastest: bool
    customer_preference: bool  #: the option the buyer chose at checkout
    carrier_degraded: bool  #: label creation at this carrier is failing


# ─── Trackings ───────────────────────────────────────────────────────────────


class CarrierStatus(TypedDict, total=False):
    code: str
    detail: str
    message: str


class TrackingStatus(TypedDict, total=False):
    code: str  #: see :class:`TrackingStatusCode`
    detail: str
    message: str
    location: str
    date: str
    carrier: CarrierStatus  #: raw status reported by the carrier


class TrackingCarrier(TypedDict, total=False):
    shipment_id: str
    tracking_url: str


class Tracking(TypedDict, total=False):
    id: str
    shipment_id: str
    order_id: str
    direction: Direction
    carrier: TrackingCarrier
    status: TrackingStatus  #: current status
    history: List[TrackingStatus]  #: every status so far
    delivery_planned_date: str
    created_at: str
    updated_at: str


# ─── Address book ────────────────────────────────────────────────────────────


class AddressBilling(TypedDict, total=False):
    name: str
    surname: str
    phone: str
    email: str
    tax_id: str
    company: str
    external_id: Optional[str]
    address: Address


class AddressBookRequest(TypedDict, total=False):
    """Body for creating or updating an address book entry.

    Creating needs ``name`` and an ``address`` with street, city, state and country code.
    On update, only the fields you send are changed.
    """

    name: str
    company: str
    tax_id: str
    sales_channel_customer_id: str
    phone: Phone
    email: Email
    address: Address
    billing: AddressBilling


class AddressBookEntry(AddressBookRequest, total=False):
    id: str
    user_id: str


# ─── Warehouses ──────────────────────────────────────────────────────────────


class Company(TypedDict, total=False):
    name: str
    tax_id: str
    tax_office: str


class WarehouseRequest(TypedDict, total=False):
    """Body for creating (name, person_name, phone and address required) or updating a warehouse."""

    name: str
    person_name: str
    company: Company
    phone: Phone
    email: Email
    address: Address


class Warehouse(WarehouseRequest, total=False):
    """A sender address."""

    id: str
    user_id: str
    default: bool
    created_at: str
    updated_at: str
    deleted_at: Optional[str]


# ─── Carriers ────────────────────────────────────────────────────────────────


class Carrier(TypedDict, total=False):
    id: str
    name: str
    logo_url: str
    phone: str
    available_services: List[str]


class DesiRange(TypedDict, total=False):
    min: float
    max: float


class CarrierServiceConditions(TypedDict, total=False):
    desi: DesiRange
    location: List[Any]


class CarrierService(TypedDict, total=False):
    id: str
    carrier_id: str
    name: str
    delivery_time: int  #: hours
    description: str
    rate_endpoint_available: bool
    conditions: CarrierServiceConditions


class HeavyLoadFee(TypedDict, total=False):
    min_kg: float
    max_kg: float
    min_desi: float
    max_desi: float
    price: float


class CarrierAccountService(TypedDict, total=False):
    id: str
    currency: str
    label_support: bool
    return_support: bool
    payment_type: PaymentTypeSupport
    heavy_load_fees: List[HeavyLoadFee]  #: surcharge brackets, excluding VAT


class LabelSettings(TypedDict, total=False):
    size: str
    note: str  #: free text printed on the label


class CarrierAccountSettings(TypedDict, total=False):
    is_marketplace: bool
    denominator: float
    label: LabelSettings


class CarrierAccount(TypedDict, total=False):
    id: str
    user_id: str
    provider: str  #: ``shipink`` or ``user``
    carrier_id: str
    description: str
    warehouse_id: str
    status: str  #: active or passive
    settings: CarrierAccountSettings
    carrier_services: List[CarrierAccountService]
    created_at: str
    updated_at: str
    deleted_at: Optional[str]


# ─── Cards ───────────────────────────────────────────────────────────────────


class Card(TypedDict, total=False):
    id: str  #: pass as ``card_id`` when creating shipments on Shipink agreements
    type: str
    name: str
    card_number: str  #: masked
    expire_year: str
    expire_month: str
    holder_name: str
    default: bool


# ─── Helpers ─────────────────────────────────────────────────────────────────


def has_price(rate: Rate) -> bool:
    """False when the price is 0, which means "no price for this route", not free."""
    return ((rate.get("carrier_service") or {}).get("price") or 0) > 0


def requires_card(rate: Rate) -> bool:
    """True for a Shipink agreement, which needs a ``card_id`` on the shipment."""
    return (rate.get("carrier_service") or {}).get("provider") == "shipink"


def is_label_ready(label: ShipmentLabel) -> bool:
    """Whether the label can be downloaded."""
    return label.get("process") == "ready"
