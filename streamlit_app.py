"""Gramik chat simulator. WhatsApp is not connected; this screen stands in for it.

Sidebar: who you are chatting as, sample messages, reset.
Views: Chat (scrollable thread, message box pinned at the bottom), Rate board, Deals.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database.models import Listing, Message, Order, OrderAllocation, Vendor
from app.database.session import init_db, reset_database, session_scope
from app.services.chat import Speaker, handle_message
from app.services.format import money, quantity_text
from app.services.inventory import sold_out_listings, visible_listings

# The demo people, by phone. Anyone added under "Someone else" joins the list once they
# have sent a message, because their chat is in the database under their phone.
GUEST = "9999900001"
PERSONAS = {
    # Any buyer, anywhere: no saved district, so the bot reads it from the message or asks.
    GUEST: ("New buyer", "", "New buyer, any district"),
    "9810000001": ("Ramesh Yadav", "Barabanki", "Ramesh, selling in Barabanki"),
    "9810000002": ("Imran Ali", "Lucknow", "Imran, selling in Lucknow"),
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
        ["Chat", "Rate board", "Deals"],
        default="Chat",
        key="view",
        label_visibility="collapsed",
    )
    if view == "Rate board":
        _board()
    elif view == "Deals":
        _deals()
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
                with st.chat_message("assistant", avatar="🌾"):
                    st.text(message.reply_text)
                    st.caption(stamp)
        own = [row for row in history if row.original_message]
        if own and own[-1].processing_status == "awaiting_confirmation":
            yes, no = st.columns(2)
            if yes.button("Haan", type="primary", width="stretch"):
                _send("haan")
            if no.button("Nahi", width="stretch"):
                _send("nahi")

    # Top level, not inside a tab or container: Streamlit pins it to the bottom.
    typed = st.chat_input("Message")
    if typed and typed.strip():
        _send(typed.strip())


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


def _board() -> None:
    cluster = st.selectbox("District", ["All districts", *CLUSTERS])
    chosen = None if cluster == "All districts" else cluster
    with session_scope() as session:
        rows = [_board_row(listing) for listing in visible_listings(session, chosen)]
        # Kept in view so a sold-out vendor does not seem to vanish after a deal.
        rows += [
            {**_board_row(listing), "Stock": "0 (sold out)", "Flag": ""}
            for listing in sold_out_listings(session, chosen)
        ]
    if not rows:
        st.info("Nothing is listed here right now.")
        return
    st.caption(
        "Live listings. Stock falls when a deal is confirmed; a vendor who sold everything "
        "stays at the bottom as sold out until they post again. "
        "Flag = the rate is more than 25% away from other sellers in that district (from every "
        "district when it has fewer than two other sellers)."
    )
    st.dataframe(rows, hide_index=True, width="stretch")


def _board_row(listing: Listing) -> dict[str, str]:
    flag = {"high": "HIGH", "low": "LOW"}.get(listing.price_flag, "")
    return {
        "Product": listing.product.canonical_name,
        "Vendor": listing.vendor.name,
        "District": listing.vendor.cluster.name if listing.vendor.cluster else "",
        "Rate": f"₹{money(listing.price)}/{listing.price_unit}",
        "₹/kg": money(listing.normalized_price_per_kg),
        "Stock": quantity_text(listing.quantity_available_kg, listing.package_size_kg),
        "Flag": flag,
    }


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
