"""Gramik chat simulator. WhatsApp is not connected. This screen is the bot."""

import html
from datetime import UTC, datetime
from itertools import groupby
from zoneinfo import ZoneInfo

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
    "Imran, selling in Lucknow": ("Imran Ali", "9810000002", "Lucknow"),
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


WA_CSS = """
<style>
.block-container { padding-top: 4rem; max-width: 1100px; }  /* clear the 60px Streamlit header, or it covers the tabs */
[data-testid="stAppViewContainer"] { background: #d1d7db; }
[data-testid="stHeader"] { background: transparent; }
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child > [data-testid="stColumn"]:first-child {
  background: #fff !important;
  border-right: 1px solid #e9edef;
  min-height: 560px;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child > [data-testid="stColumn"]:nth-child(2) {
  background: #efeae2 !important;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child {
  gap: 0 !important;
  background: #fff;
  border-radius: 8px;
  overflow: hidden;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child > [data-testid="stColumn"]:first-child [data-testid="stButton"] {
  width: 100%;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child > [data-testid="stColumn"]:first-child button {
  background: #fff !important;
  color: #111b21 !important;
  border: none !important;
  border-radius: 0 !important;
  box-shadow: none !important;
  justify-content: flex-start !important;
  width: 100% !important;
  min-height: 28px !important;
  padding: 10px 16px 0 !important;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child > [data-testid="stColumn"]:first-child button > div {
  justify-content: flex-start !important;
  width: 100% !important;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child > [data-testid="stColumn"]:first-child button[kind="primary"] {
  background: #f0f2f5 !important;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child > [data-testid="stColumn"]:first-child [data-testid="stCaptionContainer"] {
  margin: -2px 0 8px 16px;
  color: #667781;
  font-size: 12px;
}
[data-testid="stTabs"] [data-testid="stHorizontalBlock"]:first-child iframe {
  display: block;
}
div[data-testid="stForm"] {
  background: #f0f2f5;
  padding: 8px 10px 0;
  margin: 0;
}
</style>
"""
IST = ZoneInfo("Asia/Kolkata")


def main() -> None:
    st.set_page_config(page_title="Gramik", page_icon="🌾", layout="wide")
    st.markdown(WA_CSS, unsafe_allow_html=True)
    init_db()
    _ensure_identity()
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


def _known_person(phone: str) -> tuple[str, str] | None:
    for _label, (name, persona_phone, cluster) in PERSONAS.items():
        if persona_phone == phone.strip():
            return name, cluster
    return None


def _lock_known_person() -> None:
    """A demo phone lives in one district. The cluster box cannot move them."""
    found = _known_person(st.session_state.get("speaker_phone", ""))
    if found is None:
        return
    name, cluster = found
    st.session_state.speaker_name = name
    st.session_state.speaker_cluster = cluster


def _identity() -> None:
    with st.expander("Name, phone, or cluster"):
        found = _known_person(st.session_state.speaker_phone)
        st.text_input("Name", key="speaker_name", disabled=found is not None)
        st.text_input("Phone", key="speaker_phone")
        if found is None:
            st.selectbox("Cluster", CLUSTERS, key="speaker_cluster")
        else:
            st.caption(f"{found[0]} is in {found[1]}. This phone is not in another district.")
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
    _lock_known_person()
    previews = _previews()
    chats, thread = st.columns([1, 2.4], gap=None)
    with chats:
        st.markdown(
            '<div style="background:#075E54;color:#fff;padding:16px;font-weight:600;">Gramik</div>',
            unsafe_allow_html=True,
        )
        for label, (name, phone, cluster) in PERSONAS.items():
            preview = previews.get(phone) or "No messages yet"
            selected = phone == st.session_state.speaker_phone.strip()
            if st.button(
                name,
                key=f"chat-{phone}",
                type="primary" if selected else "secondary",
                width="stretch",
                help=f"{cluster} · {preview}",
            ):
                st.session_state.persona_choice = label
                _apply_persona()
                st.rerun()
            st.caption(f"{cluster} · {preview}")
        with st.expander("Sample messages"):
            _action_row("Selling", SELL_ACTIONS)
            _action_row("Buying", BUY_ACTIONS)
        _identity()

    phone = st.session_state.speaker_phone.strip()
    history: list[Message] = []
    if phone:
        with session_scope() as session:
            history = list(
                session.scalars(
                    select(Message).where(Message.sender_phone == phone).order_by(Message.id.asc())
                ).all()
            )
    with thread:
        _thread(history)
        own = [row for row in history if row.original_message]
        waiting = bool(own) and own[-1].processing_status == "awaiting_confirmation"
        if waiting:
            yes, no = st.columns(2)
            if yes.button("Haan", type="primary", width="stretch"):
                _send("haan")
            if no.button("Nahi", width="stretch"):
                _send("nahi")
        with st.form("composer", clear_on_submit=True):
            typed = st.text_input("Message", label_visibility="collapsed", placeholder="Message")
            if st.form_submit_button("Send", width="stretch") and typed.strip():
                _send(typed.strip())


def _previews() -> dict[str, str]:
    phones = [phone for _name, phone, _cluster in PERSONAS.values()]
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
            # A deal notice from the bot has no user text; preview the notice instead.
            text = " ".join((row.original_message or row.reply_text or "").split())
            if not text:
                continue
            found[phone] = text if len(text) <= 42 else f"{text[:39]}..."
    return found


def _thread(history: list[Message]) -> None:
    name = st.session_state.speaker_name.strip() or "Chat"
    place = st.session_state.speaker_cluster
    bubbles = []
    for message in history:
        stamp = _stamp(message.created_at)
        if message.original_message:
            bubbles.append(_bubble(message.original_message, outgoing=True, stamp=stamp))
        if message.reply_text:
            bubbles.append(_bubble(message.reply_text, outgoing=False, stamp=stamp))
    body = "".join(bubbles) or '<p class="empty">No messages yet</p>'
    # st.iframe replaces st.components.v1.html. Every message is html.escape()d above.
    st.iframe(
        f"""
        <style>
          html, body {{ margin: 0; background: #ECE5DD; }}
          .header {{
            background: #075E54; color: #fff; padding: 12px 14px;
            font-family: sans-serif;
          }}
          .header small {{ display: block; opacity: 0.85; font-weight: 400; }}
          .thread {{
            height: 380px; overflow-y: auto; padding: 10px 12px 18px;
            font-family: sans-serif;
            background: #efeae2;
          }}
          .bubble {{
            max-width: 78%; margin: 6px 0; padding: 7px 9px 4px;
            border-radius: 8px; white-space: pre-wrap; line-height: 1.35;
            font-size: 14px; color: #111; box-shadow: 0 1px 0 rgba(0,0,0,0.06);
          }}
          .out {{ margin-left: auto; background: #DCF8C6; border-top-right-radius: 2px; }}
          .in {{ margin-right: auto; background: #fff; border-top-left-radius: 2px; }}
          .time {{ display: block; text-align: right; font-size: 11px; color: #667781; }}
          .empty {{ color: #667781; text-align: center; margin-top: 140px; }}
        </style>
        <div class="header"><b>{html.escape(name)}</b><small>{html.escape(place)}</small></div>
        <div class="thread" id="thread">{body}</div>
        <script>
          const box = document.getElementById("thread");
          function pin() {{ if (box) box.scrollTop = box.scrollHeight; }}
          pin();
          requestAnimationFrame(pin);
        </script>
        """,
        height=440,
    )


def _bubble(text: str, *, outgoing: bool, stamp: str) -> str:
    side = "out" if outgoing else "in"
    return (
        f'<div class="bubble {side}">{html.escape(text)}'
        f'<span class="time">{html.escape(stamp)}</span></div>'
    )


def _stamp(moment: datetime | None) -> str:
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(IST).strftime("%d %b, %I:%M %p")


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
