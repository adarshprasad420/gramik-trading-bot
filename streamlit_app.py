"""Gramik chat simulator. WhatsApp is not connected; this screen stands in for it.

Sidebar: who you are chatting as, sample messages, reset.
Views: Chat (scrollable thread, message box pinned at the bottom), Rate board, Deals, and
Gramik live, the company's own screen.

Chat, Rate board and Gramik live redraw themselves every REFRESH seconds. Open the app in
two windows: a rate changed in one shows up in the other without a click.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database.models import Listing, Message, Order, OrderAllocation, Vendor
from app.database.session import init_db, reset_database, session_scope
from app.services import live
from app.services.chat import Speaker, handle_message
from app.services.format import money, quantity_text
from app.services.inventory import sold_out_listings, visible_listings

# How often a live view re-reads the database. This is polling: right for one machine and
# a demo. docs/REALTIME.md says what replaces it when the changes are pushed.
REFRESH = "2s"
VIEWS = ["Chat", "Rate board", "Deals", "Gramik live"]

# The demo people, by phone. Anyone added under "Someone else" joins the list once they
# have sent a message, because their chat is in the database under their phone.
GUEST = "9999900001"
PERSONAS = {
    # Any buyer, anywhere: no saved district, so the bot reads it from the message or asks.
    GUEST: ("New buyer", "", "New buyer, any district"),
    "9810000001": ("Ramesh Yadav", "Barabanki", "Ramesh, selling in Barabanki"),
    "9810000002": ("Imran Ali", "Lucknow", "Imran, selling in Lucknow"),
    "9810000005": ("Anita Sharma", "Lucknow", "Anita, selling in Lucknow"),
    "9811111111": ("Sunil", "Lucknow", "Sunil, buying in Lucknow"),
    "9811111112": ("Geeta", "Hardoi", "Geeta, buying in Hardoi"),
}
CLUSTERS = ["Lucknow", "Barabanki", "Sitapur", "Unnao", "Hardoi", "Raebareli", "Sultanpur"]
SAMPLES = {
    "Selling": [
        "DAP 1320 me 40 bag hai",
        "DAP ka rate 1300 kar do",
        "DAP khatam, hata do",
    ],
    "Buying": [
        "DAP 250 bag chahiye",
        "DAP ka rate kya hai",
        "Urea 20 bag chahiye",
        "DAP 30 bag chahiye, Mau se hu",
        "Khad kya kya milta hai?",
    ],
}
IST = ZoneInfo("Asia/Kolkata")


def main() -> None:
    st.set_page_config(page_title="Gramik", page_icon="🌾", layout="wide")
    init_db()
    _ensure_identity()
    _sidebar()
    # Not st.tabs: a message box inside a tab sits in the page flow and moves when the
    # Haan / Nahi row comes and goes. Drawn at the top level, it is pinned to the bottom.
    view = st.segmented_control(
        "View",
        VIEWS,
        default="Chat",
        key="view",
        label_visibility="collapsed",
    )
    if view == "Rate board":
        _board()
    elif view == "Deals":
        _deals()
    elif view == "Gramik live":
        _live()
    else:
        _chat()


# ---------------------------------------------------------------- who is chatting


def _ensure_identity() -> None:
    if "speaker_name" not in st.session_state:
        st.session_state.districts = {}
        st.session_state.persona_choice = GUEST
        _apply_persona()


def _apply_persona() -> None:
    people = _people()
    phone = _resolve_choice(st.session_state.persona_choice, people)
    if phone is None:
        return
    name, cluster, _label = people[phone]
    st.session_state.speaker_name = name
    st.session_state.speaker_phone = phone
    st.session_state.speaker_cluster = cluster


def _typed_someone_else() -> None:
    """Editing the fields makes a new person; no one in the list is selected."""
    st.session_state.persona_choice = None
    _remember_district()


def _remember_district() -> None:
    phone = st.session_state.speaker_phone.strip()
    if phone:
        st.session_state.setdefault("districts", {})[phone] = st.session_state.speaker_cluster


def _speaker() -> Speaker:
    return Speaker(
        name=st.session_state.speaker_name.strip(),
        phone=st.session_state.speaker_phone.strip(),
        cluster_name=st.session_state.speaker_cluster,
    )


def _people() -> dict[str, tuple[str, str, str]]:
    """phone -> (name, district, label): the demo people, then everyone else who has chatted."""
    people = dict(PERSONAS)
    with session_scope() as session:
        rows = session.execute(
            select(Message.sender_phone, Message.sender_name)
            .where(Message.original_message != "")
            .order_by(Message.id.desc())
        ).all()
        for phone, name in rows:
            if phone in people or not name:
                continue
            district = _district_of(session, phone)
            # The label must never change: Streamlit remembers the choice by its text.
            people[phone] = (name, district, f"{name} ({phone})")
    return people


def _resolve_choice(value: str | None, people: dict[str, tuple[str, str, str]]) -> str | None:
    """The phone for the radio's value. An older Streamlit run may hand back the label."""
    if value is None or value in people:
        return value
    for phone, (_name, _district, label) in people.items():
        if value == label or value.startswith(label):
            return phone
    return None


def _district_of(session, phone: str) -> str:
    """Chosen this session, else the seller's district, else the last place in the chat."""
    remembered = st.session_state.get("districts", {}).get(phone)
    if remembered:
        return remembered
    vendor = session.scalar(select(Vendor).where(Vendor.phone == phone))
    if vendor is not None and vendor.cluster is not None:
        return vendor.cluster.name
    for data in session.scalars(
        select(Message.extracted_data)
        .where(Message.sender_phone == phone)
        .order_by(Message.id.desc())
    ):
        for item in (data or {}).get("items") or []:
            if item.get("location") in CLUSTERS:
                return item["location"]
    return CLUSTERS[0]


def _sidebar() -> None:
    with st.sidebar:
        st.title("🌾 Gramik")
        st.caption("Each person has their own chat with the bot, like on WhatsApp.")
        if "select_next" in st.session_state:
            # Set before the radio exists: a new person's first message adds them to it.
            st.session_state.persona_choice = st.session_state.pop("select_next")
        people = _people()
        # None when their chat was cleared and they are no longer in the list.
        st.session_state.persona_choice = _resolve_choice(st.session_state.persona_choice, people)
        previews = _previews(list(people))
        st.radio(
            "Chat as",
            list(people),
            index=None,
            key="persona_choice",
            on_change=_apply_persona,
            format_func=lambda phone: people[phone][2],
            # The last message changes all the time, so it goes in the caption, not the label.
            captions=[_caption(phone, people, previews.get(phone)) for phone in people],
        )

        with st.expander("Someone else", expanded=st.session_state.persona_choice is None):
            st.text_input("Name", key="speaker_name", on_change=_typed_someone_else)
            st.text_input("Phone", key="speaker_phone", on_change=_typed_someone_else)
            st.selectbox(
                "District",
                ["", *CLUSTERS],
                key="speaker_cluster",
                on_change=_typed_someone_else,
                format_func=lambda name: name or "Not set (the bot asks)",
            )
            st.caption("Send a message and they are added to the list above.")

        st.subheader("Sample messages")
        for group, texts in SAMPLES.items():
            st.caption(group)
            for text in texts:
                if st.button(text, key=f"sample-{text}", width="stretch"):
                    _send(text)

        st.divider()
        if st.button("Clear this chat", width="stretch"):
            _clear_chat()
        st.button("Reset demo data", width="stretch", on_click=_reset)


def _reset() -> None:
    reset_database()
    st.session_state.districts = {}
    st.session_state.persona_choice = GUEST
    _apply_persona()


def _caption(phone: str, people: dict, preview: str | None) -> str:
    parts = [] if phone in PERSONAS else [people[phone][1]]
    if preview:
        parts.append(preview)
    return " · ".join(parts)


def _previews(phones: list[str]) -> dict[str, str]:
    """Last line of each chat, for the sidebar."""
    found: dict[str, str] = {}
    with session_scope() as session:
        for phone in phones:
            row = session.scalars(
                select(Message)
                .where(Message.sender_phone == phone)
                .order_by(Message.id.desc())
                .limit(1)
            ).first()
            if row is None:
                continue
            # A deal notice from the bot has no user text; show the notice instead.
            text = " ".join((row.original_message or row.reply_text or "").split())
            if text:
                found[phone] = text if len(text) <= 28 else f"{text[:25]}..."
    return found


# ---------------------------------------------------------------- chat


def _chat() -> None:
    speaker = _speaker()
    place = speaker.cluster_name or "district not set: say it in the message"
    st.markdown(f"**{speaker.name or 'Chat'}** · {place}")
    _thread()
    # Top level, not inside a tab or container: Streamlit pins it to the bottom.
    typed = st.chat_input("Message")
    if typed and typed.strip():
        _send(typed.strip())


@st.fragment(run_every=REFRESH)
def _thread() -> None:
    """The messages. Redrawn on a timer, so an alert or a deal notice arrives by itself,
    the way a WhatsApp message would.
    """
    speaker = _speaker()
    history: list[Message] = []
    if speaker.phone:
        with session_scope() as session:
            history = list(
                session.scalars(
                    select(Message)
                    .where(Message.sender_phone == speaker.phone)
                    .order_by(Message.id.asc())
                ).all()
            )

    # Fixed height = its own scroll bar. It scrolls to the newest message by itself.
    # Haan / Nahi sit inside it, after the last reply, so nothing moves the message box.
    with st.container(height=520, border=True, autoscroll=True):
        if not history:
            st.caption("No messages yet. Type below or pick a sample message in the sidebar.")
        for message in history:
            stamp = _stamp(message.created_at)
            if message.original_message:
                with st.chat_message("user"):
                    st.text(message.original_message)
                    st.caption(stamp)
            if message.reply_text:
                # A bell marks what the bot sent unasked: someone else changed the market.
                pushed = (message.extracted_data or {}).get("kind") == "alert"
                with st.chat_message("assistant", avatar="🔔" if pushed else "🌾"):
                    st.text(message.reply_text)
                    st.caption(stamp)
        own = [row for row in history if row.original_message]
        if own and own[-1].processing_status == "awaiting_confirmation":
            yes, no = st.columns(2)
            if yes.button("Haan", type="primary", width="stretch"):
                _send("haan")
            if no.button("Nahi", width="stretch"):
                _send("nahi")


def _stamp(moment: datetime | None) -> str:
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(IST).strftime("%d %b, %I:%M %p")


def _send(text: str) -> None:
    if not st.session_state.speaker_phone.strip() or not st.session_state.speaker_name.strip():
        st.warning("Set a name and phone first.")
        return
    with session_scope() as session:
        handle_message(session, _speaker(), text)
    if st.session_state.persona_choice is None:
        # A new person: select them in the list once their first message is saved.
        _remember_district()
        st.session_state.select_next = st.session_state.speaker_phone.strip()
    st.rerun()


def _clear_chat() -> None:
    phone = st.session_state.speaker_phone.strip()
    if phone:
        with session_scope() as session:
            session.query(Message).filter(Message.sender_phone == phone).delete()
    st.rerun()


# ---------------------------------------------------------------- rate board


@st.fragment(run_every=REFRESH)
def _board() -> None:
    cluster = st.selectbox("District", ["All districts", *CLUSTERS], key="board_district")
    chosen = None if cluster == "All districts" else cluster
    with session_scope() as session:
        changes = live.last_changes(session)

        def changed(listing: Listing) -> str:
            event = changes.get(listing.id)
            return "" if event is None else live.short(event)

        rows = [
            _board_row(listing, changed(listing)) for listing in visible_listings(session, chosen)
        ]
        # Kept in view so a sold-out vendor does not seem to vanish after a deal.
        rows += [
            {**_board_row(listing, changed(listing)), "Stock": "0 (sold out)", "Flag": ""}
            for listing in sold_out_listings(session, chosen)
        ]
    if not rows:
        st.info("Nothing is listed here right now.")
        return
    st.caption(
        "Live listings, NPL products only. This table refreshes by itself: a rate or stock "
        "changed by any seller shows here within 2 seconds. A vendor who sold everything "
        "stays at the bottom as sold out until they post again. "
        "Flag = the rate is more than 25% away from other sellers in that district (from every "
        "district when it has fewer than two other sellers)."
    )
    st.dataframe(rows, hide_index=True, width="stretch")


def _board_row(listing: Listing, last_change: str) -> dict[str, str]:
    flag = {"high": "HIGH", "low": "LOW"}.get(listing.price_flag, "")
    return {
        "Product": listing.product.canonical_name,
        "Vendor": listing.vendor.name,
        "District": listing.vendor.cluster.name if listing.vendor.cluster else "",
        "Rate": f"₹{money(listing.price)}/{listing.price_unit}",
        "₹/kg": money(listing.normalized_price_per_kg),
        "Stock": quantity_text(listing.quantity_available_kg, listing.package_size_kg),
        "Last change": last_change,
        "Flag": flag,
    }


# ---------------------------------------------------------------- Gramik live

# One colour per seller, in this fixed order (checked for colour-blind separation).
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
INK = "#1C241C"
MUTED = "#666666"
GRID = "#DDD8CB"


@st.fragment(run_every=REFRESH)
def _live() -> None:
    """Gramik's own screen: every seller's rate and stock, and every change as it happens."""
    with session_scope() as session:
        newest = live.latest_event_id(session)
        seen = st.session_state.get("seen_event")
        arrived = live.feed(session, limit=3, after_id=seen) if seen is not None else []
        st.session_state.seen_event = newest
        figures = live.numbers(session)
        products = live.products_on_board(session)
        if st.session_state.get("live_product") not in products:
            st.session_state.live_product = "DAP" if "DAP" in products else None
        feed = live.feed(session, limit=40)
        market = live.overview(session)
        demand = live.waiting(session)

    st.markdown("### Gramik live")
    st.caption(
        "The NPL market as Gramik sees it: every seller's rate and stock, and every change the "
        "moment it is confirmed. Nothing here needs a click; it refreshes every 2 seconds."
    )
    for row in reversed(arrived):
        st.toast(f"{row['Seller']} · {row['Product']}: {row['Change']}", icon="🔔")

    for column, (label, value) in zip(st.columns(len(figures)), figures.items(), strict=True):
        column.metric(label, value, border=True)

    left, right = st.columns([5, 3], gap="large")
    with left:
        pick_product, pick_district = st.columns(2)
        product = pick_product.selectbox("Product", products, key="live_product")
        district = pick_district.selectbox(
            "District", ["All districts", *CLUSTERS], key="live_district"
        )
        chosen = None if district == "All districts" else district
        if product is None:
            st.info("Nothing is listed right now.")
        else:
            _one_product(product, chosen)
    with right:
        st.markdown("**Live feed**")
        st.caption("Every change, newest first. The bell line is who the bot messaged about it.")
        with st.container(height=640, border=True):
            for row in feed:
                st.markdown(
                    f"**{row['Seller']}** · {row['Product']} · {row['District']}"
                    f" &nbsp; :gray[{row['When']}]  \n{row['Change']}"
                )
                if row["Alert sent to"]:
                    st.caption(f"🔔 {row['Alert sent to']}")

    st.markdown("**All products**")
    st.caption("One row per product per district. Gap = highest rate minus lowest.")
    st.dataframe(market, hide_index=True, width="stretch")

    st.markdown("**Buyers waiting**")
    st.caption(
        "Asked for a product in the last 24 hours and have not bought it. They are messaged "
        'when it gets cheaper for them or comes into stock. "no seller" is demand nobody serves.'
    )
    if demand:
        st.dataframe(demand, hide_index=True, width="stretch")
    else:
        st.caption("Nobody is waiting right now.")


def _one_product(product: str, district: str | None) -> None:
    with session_scope() as session:
        rows = live.ladder(session, product, district)
        gap = live.spread(session, product, district)
        points = live.rate_history(session, product, district)
        slots = live.seller_slots(session, product)
    st.markdown(f"**{product}: who sells at what**")
    if gap is None:
        st.caption("No seller has stock here.")
    else:
        st.caption(
            f"{gap['sellers']} sellers from {gap['lowest']} to {gap['highest']}: "
            f"{gap['gap']} apart. Rates flagged HIGH or LOW are not counted in the gap."
        )
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")
    if points:
        st.markdown(f"**{product} rate per seller**")
        st.caption(
            "A step is a rate change. Flagged rates are left out so small gaps stay visible."
        )
        st.altair_chart(_rate_chart(points, slots), width="stretch")


def _rate_chart(points: list[dict], slots: dict[str, int]) -> alt.LayerChart:
    frame = pd.DataFrame(points)
    frame["time"] = frame["time"].dt.tz_convert(IST).dt.tz_localize(None)
    sellers = sorted(frame["seller"].unique(), key=lambda name: slots.get(name, 99))
    colours = [SERIES[slots.get(name, 0) % len(SERIES)] for name in sellers]
    ends = frame[~frame["change"]].assign(
        label=lambda rows: (
            rows["seller"].str.split().str[0] + " ₹" + rows["rate"].round().astype(int).astype(str)
        )
    )
    colour = alt.Color(
        "seller:N",
        scale=alt.Scale(domain=sellers, range=colours),
        legend=alt.Legend(title=None, orient="top", labelColor=INK, symbolType="stroke"),
    )
    base = alt.Chart(frame).encode(
        x=alt.X(
            "time:T",
            title=None,
            axis=alt.Axis(grid=False, labelColor=MUTED, tickColor=GRID, tickCount=5),
        ),
        y=alt.Y(
            "rate:Q",
            title="₹ per bag",
            scale=alt.Scale(zero=False, nice=True, padding=12),
            axis=alt.Axis(
                gridColor=GRID, domain=False, ticks=False, labelColor=MUTED, titleColor=MUTED
            ),
        ),
        color=colour,
    )
    tips = [
        alt.Tooltip("seller:N", title="Seller"),
        alt.Tooltip("rate:Q", title="₹ per bag", format=",.0f"),
        alt.Tooltip("time:T", title="Since", format="%d %b, %I:%M %p"),
    ]
    lines = base.mark_line(interpolate="step-after", strokeWidth=2)
    changes = (
        base.transform_filter(alt.datum.change)
        .mark_point(size=70, filled=True, opacity=1, stroke="#F7F4EC", strokeWidth=2)
        .encode(tooltip=tips)
    )
    # A wide invisible target, so the tooltip does not need a pixel-perfect hover.
    targets = base.mark_point(size=500, opacity=0).encode(tooltip=tips)
    labels = (
        alt.Chart(ends)
        .mark_text(align="left", dx=8, fontSize=12, color=INK)
        .encode(x="time:T", y="rate:Q", text="label:N")
    )
    return (
        alt.layer(lines, changes, labels, targets)
        .properties(height=280, padding={"left": 4, "top": 4, "right": 96, "bottom": 4})
        .configure_view(stroke=None)
    )


# ---------------------------------------------------------------- deals


def _deals() -> None:
    phone = st.session_state.speaker_phone.strip()
    st.markdown(f"Deals for **{st.session_state.speaker_name}**")
    with session_scope() as session:
        orders = session.scalars(
            select(Order)
            .where(Order.buyer_phone == phone)
            .options(
                selectinload(Order.allocations)
                .selectinload(OrderAllocation.listing)
                .selectinload(Listing.vendor),
                selectinload(Order.product),
            )
            .order_by(Order.id.desc())
        ).all()
        sold = session.scalars(
            select(OrderAllocation)
            .join(Listing)
            .join(Vendor)
            .where(Vendor.phone == phone)
            .options(
                selectinload(OrderAllocation.order),
                selectinload(OrderAllocation.listing).selectinload(Listing.product),
            )
            .order_by(OrderAllocation.id.desc())
        ).all()
        bought_rows = [
            {
                "Product": order.product.canonical_name,
                "From": row.listing.vendor.name,
                "Phone": row.listing.vendor.phone,
                "Quantity": quantity_text(row.allocated_quantity_kg, row.listing.package_size_kg),
                "₹/kg": money(row.agreed_price_per_kg),
            }
            for order in orders
            for row in order.allocations
        ]
        sold_rows = [
            {
                "Product": row.listing.product.canonical_name,
                "To": row.order.buyer_name or "Buyer",
                "Phone": row.order.buyer_phone or "",
                "Quantity": quantity_text(row.allocated_quantity_kg, row.listing.package_size_kg),
                "₹/kg": money(row.agreed_price_per_kg),
            }
            for row in sold
        ]
    st.subheader("Bought")
    if bought_rows:
        st.dataframe(bought_rows, hide_index=True, width="stretch")
    else:
        st.caption("No purchases yet.")
    st.subheader("Sold")
    if sold_rows:
        st.dataframe(sold_rows, hide_index=True, width="stretch")
    else:
        st.caption("No sales yet.")


if __name__ == "__main__":
    main()
