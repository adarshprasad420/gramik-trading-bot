from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import (
    ALLOCATION_STATUSES,
    EVENT_KINDS,
    INTENTS,
    LISTING_STATUSES,
    MESSAGE_CONFIRMATION_STATUSES,
    MESSAGE_PROCESSING_STATUSES,
    ORDER_STATUSES,
    sql_in,
)
from app.database.base import Base


class Cluster(Base):
    """A district-sized market. Rates differ by district, so this is the rate board."""

    __tablename__ = "clusters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    name: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)

    district: Mapped[str] = mapped_column(String(100), nullable=False)

    state: Mapped[str] = mapped_column(String(100), nullable=False)

    # District headquarters, used only to approximate distance between clusters.
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    vendors: Mapped[list["Vendor"]] = relationship(back_populates="cluster")


class Vendor(Base):
    """A distributor or retailer who posts stock. Identity comes from the phone."""

    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    name: Mapped[str] = mapped_column(String(120), nullable=False)

    phone: Mapped[str] = mapped_column(String(20), unique=True, index=True, nullable=False)

    location_text: Mapped[str] = mapped_column(String(255), nullable=False)

    cluster_id: Mapped[int | None] = mapped_column(
        ForeignKey("clusters.id", ondelete="SET NULL"),
        nullable=True,
    )

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    cluster: Mapped[Cluster | None] = relationship(back_populates="vendors")
    listings: Mapped[list["Listing"]] = relationship(back_populates="vendor")


class Product(Base):
    """Canonical agri input. Messages may say uria, यूरिया, or urea; the row is one."""

    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    canonical_name: Mapped[str] = mapped_column(
        String(120), unique=True, index=True, nullable=False
    )

    category: Mapped[str | None] = mapped_column(String(80), nullable=True)

    base_unit: Mapped[str] = mapped_column(String(20), nullable=False)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    listings: Mapped[list["Listing"]] = relationship(back_populates="product")
    orders: Mapped[list["Order"]] = relationship(back_populates="product")


class Listing(Base):
    """Current offer. One row per vendor per product; updates rewrite this row."""

    __tablename__ = "listings"

    __table_args__ = (
        CheckConstraint("price > 0", name="ck_listing_positive_price"),
        CheckConstraint(
            "package_size_kg IS NULL OR package_size_kg > 0",
            name="ck_listing_positive_package_size",
        ),
        CheckConstraint(
            "quantity_available_kg >= 0",
            name="ck_listing_non_negative_stock",
        ),
        CheckConstraint(
            "normalized_price_per_kg > 0",
            name="ck_listing_positive_normalized_price",
        ),
        CheckConstraint(sql_in("status", LISTING_STATUSES), name="ck_listing_status"),
        CheckConstraint(
            sql_in("price_flag", ("ok", "high", "low", "unknown")),
            name="ck_listing_price_flag",
        ),
        UniqueConstraint("vendor_id", "product_id", name="uq_vendor_product_listing"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), nullable=False, index=True)

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False, index=True)

    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    price_unit: Mapped[str] = mapped_column(String(20), nullable=False)

    package_size_kg: Mapped[Decimal | None] = mapped_column(Numeric(10, 3), nullable=True)

    quantity_available_kg: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)

    normalized_price_per_kg: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)

    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False, index=True)

    price_flag: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)

    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    vendor: Mapped[Vendor] = relationship(back_populates="listings")
    product: Mapped[Product] = relationship(back_populates="listings")
    allocations: Mapped[list["OrderAllocation"]] = relationship(back_populates="listing")


class Order(Base):
    """A buyer's request. The confirmed price lives on each allocation, not here."""

    __tablename__ = "orders"

    __table_args__ = (
        CheckConstraint(
            "requested_quantity_kg > 0",
            name="ck_order_positive_requested_quantity",
        ),
        CheckConstraint(sql_in("status", ORDER_STATUSES), name="ck_order_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    buyer_name: Mapped[str | None] = mapped_column(String(120), nullable=True)

    buyer_phone: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)

    buyer_location: Mapped[str] = mapped_column(String(255), nullable=False)

    cluster_id: Mapped[int | None] = mapped_column(ForeignKey("clusters.id"), nullable=True)

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False, index=True)

    requested_quantity_kg: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)

    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    product: Mapped[Product] = relationship(back_populates="orders")
    cluster: Mapped[Cluster | None] = relationship()
    allocations: Mapped[list["OrderAllocation"]] = relationship(back_populates="order")


class OrderAllocation(Base):
    """One slice of a deal. A 250 bag order can have two of these rows."""

    __tablename__ = "order_allocations"

    __table_args__ = (
        CheckConstraint(
            "allocated_quantity_kg > 0",
            name="ck_allocation_positive_quantity",
        ),
        CheckConstraint(
            "agreed_price_per_kg > 0",
            name="ck_allocation_positive_price",
        ),
        CheckConstraint(sql_in("status", ALLOCATION_STATUSES), name="ck_allocation_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), nullable=False, index=True)

    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"), nullable=False, index=True)

    allocated_quantity_kg: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)

    agreed_price_per_kg: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)

    status: Mapped[str] = mapped_column(String(20), default="confirmed", nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    order: Mapped[Order] = relationship(back_populates="allocations")
    listing: Mapped[Listing] = relationship(back_populates="allocations")


class Message(Base):
    """Every inbound text and the bot's reply. This is the audit trail."""

    __tablename__ = "messages"

    __table_args__ = (
        CheckConstraint(sql_in("intent", INTENTS), name="ck_message_intent"),
        CheckConstraint(
            sql_in("processing_status", MESSAGE_PROCESSING_STATUSES),
            name="ck_message_processing_status",
        ),
        CheckConstraint(
            sql_in("confirmation_status", MESSAGE_CONFIRMATION_STATUSES),
            name="ck_message_confirmation_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    original_message: Mapped[str] = mapped_column(Text, nullable=False)

    sender_phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)

    sender_name: Mapped[str | None] = mapped_column(String(120), nullable=True)

    language: Mapped[str] = mapped_column(String(20), nullable=False, default="hinglish")

    intent: Mapped[str] = mapped_column(String(40), nullable=False, index=True)

    extracted_data: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    processing_status: Mapped[str] = mapped_column(String(40), nullable=False, index=True)

    confirmation_status: Mapped[str] = mapped_column(String(20), nullable=False)

    reply_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    listing_id: Mapped[int | None] = mapped_column(
        ForeignKey("listings.id", ondelete="SET NULL"),
        nullable=True,
    )

    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class ListingEvent(Base):
    """One row per change to a listing. Never edited.

    The listing row only holds the present. This table holds how it got there: the live
    feed, the "↓ ₹20" on the board, the price chart and the alerts are all read from it.
    """

    __tablename__ = "listing_events"

    __table_args__ = (CheckConstraint(sql_in("kind", EVENT_KINDS), name="ck_event_kind"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )

    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), nullable=False)

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False, index=True)

    cluster_id: Mapped[int | None] = mapped_column(ForeignKey("clusters.id"), nullable=True)

    kind: Mapped[str] = mapped_column(String(20), nullable=False)

    # ₹/kg and kg before and after. None on the side that does not exist (a new listing
    # has no "before").
    old_price_per_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)

    new_price_per_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)

    old_quantity_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 3), nullable=True)

    new_quantity_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 3), nullable=True)

    package_size_kg: Mapped[Decimal | None] = mapped_column(Numeric(10, 3), nullable=True)

    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"), nullable=True
    )

    # Who was sent an alert for this change: [{"name": ..., "role": "seller" | "buyer"}].
    notified: Mapped[list | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
        index=True,
    )

    listing: Mapped[Listing] = relationship()
    vendor: Mapped[Vendor] = relationship()
    product: Mapped[Product] = relationship()
    cluster: Mapped[Cluster | None] = relationship()


class Interest(Base):
    """A buyer asked for a product or its rate. One row per buyer per product.

    It says who to tell when that product gets cheaper or comes back in stock, and it
    shows Gramik the demand that is still waiting. Dropped when the buyer's deal is confirmed.
    """

    __tablename__ = "interests"

    __table_args__ = (UniqueConstraint("buyer_phone", "product_id", name="uq_buyer_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    buyer_phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)

    buyer_name: Mapped[str | None] = mapped_column(String(120), nullable=True)

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False, index=True)

    district: Mapped[str] = mapped_column(String(100), nullable=False)

    quantity_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 3), nullable=True)

    asked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    product: Mapped[Product] = relationship()
