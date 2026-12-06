"""Gramik chat simulator. WhatsApp is not connected. This screen is the bot."""

from itertools import groupby

import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database.models import Listing, Message, Order, OrderAllocation, Vendor
from app.database.session import init_db, reset_database, session_scope
from app.services.chat import Speaker, handle_message
from app.services.format import money, quantity_text
from app.services.inventory import visible_listings

PERSONAS = {
    "Ramesh, selling in Barabanki": ("Ramesh Yadav", "9810000001", "Barabanki"),
    "Sunil, buying in Lucknow": ("Sunil", "9811111111", "Lucknow"),
    "Geeta, buying in Hardoi": ("Geeta", "9811111112", "Hardoi"),
}
CLUSTERS = [
    "Lucknow",
    "Barabanki",
    "Sitapur",
    "Unnao",
    "Hardoi",
    "Raebareli",
    "Sultanpur",
]
SELL_ACTIONS = [
    ("Post DAP", "DAP 1320 me 40 bag hai"),
    ("Change DAP rate", "DAP ka rate 1300 kar do"),
    ("Remove DAP", "DAP khatam, hata do"),
]
BUY_ACTIONS = [
    ("Buy 250 bags", "DAP 250 bag chahiye"),
    ("Check DAP rate", "DAP ka rate kya hai"),
    ("Ask for paddy seed", "Paddy seed 10 bag chahiye"),
]


def main() -> None:
    st.set_page_config(page_title="Gramik", page_icon="🌾", layout="centered")
    init_db()
    _ensure_identity()
    st.title("Gramik")
    st.caption("Chat like WhatsApp. A listing or a deal is saved only after Haan.")
    _identity()
    chat_tab, board_tab, deals_tab = st.tabs(["Chat", "Rate board", "Deals"])
    with chat_tab:
        _chat()
    with board_tab:
        _board()
    with deals_tab:
        _deals()


def _ensure_identity() -> None:
    if "speaker_name" in st.session_state:
        return
    st.session_state.persona_choice = "Sunil, buying in Lucknow"
    name, phone, cluster = PERSONAS[st.session_state.persona_choice]
    st.session_state.speaker_name = name
    st.session_state.speaker_phone = phone
    st.session_state.speaker_cluster = cluster


def _identity() -> None:
    st.radio(
        "Who is chatting",
        list(PERSONAS),
        horizontal=True,
        key="persona_choice",
        on_change=_apply_persona,
    )
    with st.expander("Name, phone, or cluster"):
        st.text_input("Name", key="speaker_name")
        st.text_input("Phone", key="speaker_phone")
        st.selectbox("Cluster", CLUSTERS, key="speaker_cluster")
        if st.button("Clear this chat"):
            _clear_chat()
        if st.button("Reset demo data"):
            reset_database()
            st.rerun()


def _apply_persona() -> None:
    name, phone, cluster = PERSONAS[st.session_state.persona_choice]
    st.session_state.speaker_name = name
    st.session_state.speaker_phone = phone
    st.session_state.speaker_cluster = cluster


def _speaker() -> Speaker:
    return Speaker(
        name=st.session_state.speaker_name.strip(),
        phone=st.session_state.speaker_phone.strip(),
        cluster_name=st.session_state.speaker_cluster,
    )


def _chat() -> None:
    phone = st.session_state.speaker_phone.strip()
    history: list[Message] = []
    if phone:
        with session_scope() as session:
            history = list(
                session.scalars(
                    select(Message)
                    .where(Message.sender_phone == phone)
                    .order_by(Message.id.desc())
                    .limit(3)
                ).all()
            )
        history.reverse()
    with st.container(height=420):
        if not history:
            st.info("Send a message, or tap one of the buttons below.")
        for message in history:
            with st.chat_message("user"):
                st.write(message.original_message)
            if message.reply_text:
                with st.chat_message("assistant"):
                    st.write(message.reply_text)

    waiting = bool(history) and history[-1].processing_status == "awaiting_confirmation"
    if waiting:
        yes, no = st.columns(2)
        if yes.button("Haan", type="primary", width="stretch"):
            _send("haan")
        if no.button("Nahi", width="stretch"):
            _send("nahi")

    _action_row("Selling", SELL_ACTIONS)
    _action_row("Buying", BUY_ACTIONS)

    typed = st.chat_input("Write in Hindi, Hinglish, or English")
    if typed:
        _send(typed)


def _action_row(title: str, actions: list[tuple[str, str]]) -> None:
    st.caption(title)
    columns = st.columns(len(actions))
    for index, (label, text) in enumerate(actions):
        if columns[index].button(label, key=label, width="stretch"):
            _send(text)


def _clear_chat() -> None:
    phone = st.session_state.speaker_phone.strip()
    if not phone:
        return
    with session_scope() as session:
        session.query(Message).filter(Message.sender_phone == phone).delete()
    st.rerun()


def _send(text: str) -> None:
    with session_scope() as session:
        handle_message(session, _speaker(), text)
    st.rerun()


def _board() -> None:
    cluster = st.selectbox("Cluster", ["All clusters", *CLUSTERS])
    chosen = None if cluster == "All clusters" else cluster
    with session_scope() as session:
        listings = visible_listings(session, chosen)
    if not listings:
        st.info("Nothing is listed here right now.")
        return
    st.caption("A high or low mark means the rate is far from other sellers in that district.")
    for product_name, group in groupby(listings, key=lambda row: row.product.canonical_name):
        rows = list(group)
        st.subheader(product_name)
        for listing in rows:
            st.write(_board_line(listing))


def _board_line(listing: Listing) -> str:
    place = listing.vendor.cluster.name if listing.vendor.cluster else ""
    price = f"₹{money(listing.price)}/{listing.price_unit}"
    stock = quantity_text(listing.quantity_available_kg, listing.package_size_kg)
    per_kg = f"₹{money(listing.normalized_price_per_kg)}/kg"
    mark = ""
    if listing.price_flag == "high":
        mark = " · high rate"
    elif listing.price_flag == "low":
        mark = " · low rate"
    return f"{listing.vendor.name}, {place} · {price} · {stock} · {per_kg}{mark}"


def _deals() -> None:
    phone = st.session_state.speaker_phone.strip()
    if not phone:
        st.info("Add a phone number first.")
        return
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
        incoming = session.scalars(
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
        bought = [_bought_line(order) for order in orders]
        sold = [_sold_line(allocation) for allocation in incoming]
    st.markdown("**Bought**")
    if bought:
        for line in bought:
            st.write(line)
    else:
        st.caption("No purchases yet.")
    st.markdown("**Sold**")
    if sold:
        for line in sold:
            st.write(line)
    else:
        st.caption("No sales yet.")


def _bought_line(order: Order) -> str:
    parts = []
    for allocation in order.allocations:
        vendor = allocation.listing.vendor
        stock = quantity_text(allocation.allocated_quantity_kg, allocation.listing.package_size_kg)
        parts.append(f"{vendor.name} {stock}, {vendor.phone}")
    return f"{order.product.canonical_name}: {'; '.join(parts)}"


def _sold_line(allocation: OrderAllocation) -> str:
    order = allocation.order
    product = allocation.listing.product.canonical_name
    stock = quantity_text(allocation.allocated_quantity_kg, allocation.listing.package_size_kg)
    buyer = order.buyer_name or "Buyer"
    phone = order.buyer_phone or ""
    return f"{product}: {stock} to {buyer}, {phone}"


if __name__ == "__main__":
    main()
