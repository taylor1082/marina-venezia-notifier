"""Telegram Bot notification sender and message formatter."""

from __future__ import annotations

from collections import defaultdict
import html
import os

import requests

from .scidoo_client import CategoryAvailability
from .state import TransitionEvent, TransitionKind

TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_MAX_MESSAGE_LEN = 3900


class TelegramError(RuntimeError):
    """Raised when sending a Telegram message fails."""


class TelegramNotifier:
    """Sends formatted HTML notifications via Telegram Bot API."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        session: requests.Session | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        if not bot_token.strip() or not chat_id.strip():
            raise TelegramError("TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID sono obbligatori.")
        self._bot_token = bot_token.strip()
        self._chat_id = chat_id.strip()
        self._session = session or requests.Session()
        self._timeout = timeout_seconds

    @classmethod
    def from_env(cls) -> TelegramNotifier:
        """Create a notifier using TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
        return cls(bot_token=token, chat_id=chat_id)

    def send_html(self, message: str) -> None:
        """Send an HTML-formatted message to the configured Telegram chat."""
        url = f"{TELEGRAM_API_BASE}/bot{self._bot_token}/sendMessage"
        try:
            response = self._session.post(
                url,
                json={
                    "chat_id": self._chat_id,
                    "text": message,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise TelegramError(f"Errore di rete verso Telegram: {exc}") from exc

        if response.status_code != 200:
            raise TelegramError(f"Errore Telegram HTTP {response.status_code}: {response.text[:300]}")


def build_booking_url(
    host: str,
    checkin: str,
    checkout: str,
    subproperty_id: int | None = 1970,
) -> str:
    """Return a deep link that pre-fills section and dates on booking.marinadivenezia.it."""
    if subproperty_id is not None:
        return f"https://{host}/?lang=it&subproperty-id={subproperty_id}&checkin={checkin}&checkout={checkout}"
    return f"https://{host}/?lang=it&checkin={checkin}&checkout={checkout}"


def _format_eur(amount: float) -> str:
    return f"{amount:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def format_transition_message(
    event: TransitionEvent,
    host: str,
    adults: int,
    subproperty_id: int | None = 1970,
) -> str:
    """Format an Italian Telegram HTML message for a single availability state change."""
    item: CategoryAvailability = event.availability
    cat = html.escape(item.category_name)
    period_name = html.escape(item.period.name)
    dates = f"{html.escape(item.period.checkin)} → {html.escape(item.period.checkout)} ({item.period.nights} notti)"

    if event.kind == "became_available":
        lines = [
            "🟢 <b>Piazzola disponibile!</b>",
            f"🏕️ <b>Categoria:</b> {cat}",
            f"📅 <b>Periodo:</b> {period_name} — {dates}",
            f"🔢 <b>Posti liberi:</b> {item.rooms_available}",
        ]
        if item.pitch_numbers:
            preview = ", ".join(html.escape(p) for p in item.pitch_numbers[:10])
            suffix = "…" if len(item.pitch_numbers) > 10 else ""
            lines.append(f"📍 <b>Piazzole:</b> {preview}{suffix}")
        if item.min_price is not None:
            lines.append(f"💶 <b>Da:</b> € {_format_eur(item.min_price)} ({adults} adulti)")
        url = build_booking_url(host, item.period.checkin, item.period.checkout, subproperty_id=subproperty_id)
        lines.append(f'🔗 <a href="{html.escape(url, quote=True)}">Verifica e prenota ora</a>')
        return "\n".join(lines)

    return "\n".join(
        [
            "🔴 <b>Piazzola non più disponibile</b>",
            f"🏕️ <b>Categoria:</b> {cat}",
            f"📅 <b>Periodo:</b> {period_name} — {dates}",
        ]
    )


def format_grouped_transition_messages(
    events: list[TransitionEvent],
    host: str,
    adults: int,
    subproperty_id: int | None = 1970,
) -> list[str]:
    """Group multiple date-tolerance transitions per (period_name, category, kind) to prevent spam."""
    if not events:
        return []

    grouped: dict[tuple[str, str, TransitionKind], list[TransitionEvent]] = defaultdict(list)
    for event in events:
        key = (event.availability.period.name, event.availability.category_name, event.kind)
        grouped[key].append(event)

    messages: list[str] = []
    for (period_name, category_name, kind), group_events in grouped.items():
        if len(group_events) == 1:
            messages.append(
                format_transition_message(group_events[0], host, adults, subproperty_id=subproperty_id)
            )
            continue

        cat_esc = html.escape(category_name)
        period_esc = html.escape(period_name)
        if kind == "became_available":
            header = "\n".join(
                [
                    f"🟢 <b>Piazzole disponibili ({len(group_events)} combinazioni)!</b>",
                    f"🏕️ <b>Categoria:</b> {cat_esc}",
                    f"📅 <b>Ricerca:</b> {period_esc}",
                    "",
                ]
            )
            row_lines = []
            for ev in group_events:
                item = ev.availability
                url = html.escape(
                    build_booking_url(
                        host, item.period.checkin, item.period.checkout, subproperty_id=subproperty_id
                    ),
                    quote=True,
                )
                price_part = f" | da € {_format_eur(item.min_price)}" if item.min_price is not None else ""
                pitches_part = ""
                if item.pitch_numbers:
                    preview = ", ".join(html.escape(p) for p in item.pitch_numbers[:5])
                    suffix = "…" if len(item.pitch_numbers) > 5 else ""
                    pitches_part = f" [{preview}{suffix}]"
                row_lines.append(
                    f'• <b>{item.period.checkin} → {item.period.checkout}</b> ({item.period.nights}n): '
                    f'{item.rooms_available} libere{pitches_part}{price_part} — <a href="{url}">Prenota</a>'
                )
        else:
            header = "\n".join(
                [
                    f"🔴 <b>Piazzole non più disponibili ({len(group_events)} combinazioni)</b>",
                    f"🏕️ <b>Categoria:</b> {cat_esc}",
                    f"📅 <b>Ricerca:</b> {period_esc}",
                    "",
                ]
            )
            row_lines = [
                f"• {ev.availability.period.checkin} → {ev.availability.period.checkout} ({ev.availability.period.nights}n)"
                for ev in group_events
            ]

        messages.extend(_chunk_with_header(header, row_lines, TELEGRAM_MAX_MESSAGE_LEN))

    return messages


def _chunk_with_header(header: str, rows: list[str], max_len: int) -> list[str]:
    chunks: list[str] = []
    current = header
    for row in rows:
        addition = row if current == header else f"\n{row}"
        if len(current) + len(addition) > max_len and current != header:
            chunks.append(current)
            current = header + row
        else:
            current += addition
    if current:
        chunks.append(current)
    return chunks


def format_error_alert(consecutive_errors: int, error_message: str) -> str:
    """Format an alert when persistent errors exceed the configured threshold."""
    return "\n".join(
        [
            "⚠️ <b>Errore persistente - Marina di Venezia Notifier</b>",
            f"Si sono verificati <b>{consecutive_errors}</b> errori consecutivi durante il controllo.",
            f"<code>{html.escape(error_message[:500])}</code>",
        ]
    )


def format_recovery_alert() -> str:
    """Format a brief notice when monitoring recovers after an error alert."""
    return "✅ <b>Monitoraggio Marina di Venezia ripristinato</b>\nI controlli hanno ripreso a funzionare correttamente."
