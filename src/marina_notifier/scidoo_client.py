"""HTTP client for the Scidoo booking backend used by booking.marinadivenezia.it."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any
import uuid

import requests

from .config import PeriodConfig

SCIDOO_API_BASE = "https://api.scidoo.com/be"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class ScidooClientError(RuntimeError):
    """Raised when Scidoo API requests fail or return unexpected data."""


@dataclass(frozen=True)
class BookingContext:
    """Resolved property and guest identifiers needed for availability searches."""

    host: str
    shop_id: str
    subproperty_id: int
    subproperty_name: str
    adult_guest_type_id: int
    room_names: dict[int, str]
    room_type_names: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CategoryAvailability:
    """Parsed availability status for one pitch category and period."""

    period: PeriodConfig
    room_type_id: int
    category_name: str
    available: bool
    rooms_available: int
    pitch_numbers: tuple[str, ...]
    min_price: float | None
    currency: str
    unavailable_reason: str | None


class ScidooClient:
    """Client for querying Scidoo availability endpoints."""

    def __init__(
        self,
        session: requests.Session | None = None,
        timeout_seconds: float = 20.0,
        max_retries: int = 3,
        retry_backoff_seconds: float = 2.0,
    ) -> None:
        self._session = session or requests.Session()
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff_seconds
        self._search_session_id = str(uuid.uuid4())

    def _get_json(
        self,
        endpoint: str,
        params: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        url = f"{SCIDOO_API_BASE}/{endpoint.lstrip('/')}"
        headers = {
            "accept": "application/json, text/plain, */*",
            "language": "it",
            "user-agent": DEFAULT_USER_AGENT,
        }
        if extra_headers:
            headers.update(extra_headers)

        last_exc: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                response = self._session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self._timeout,
                )
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    time.sleep(self._retry_backoff * attempt)
                    continue
                raise ScidooClientError(f"Errore di rete su {url}: {exc}") from exc

            if response.status_code in (429, 500, 502, 503, 504) and attempt < self._max_retries:
                last_exc = ScidooClientError(f"HTTP {response.status_code} su {url}")
                time.sleep(self._retry_backoff * attempt)
                continue

            if response.status_code != 200:
                snippet = response.text[:300].strip()
                raise ScidooClientError(f"HTTP {response.status_code} su {url}: {snippet}")

            try:
                return response.json()
            except ValueError as exc:
                raise ScidooClientError(f"Risposta JSON non valida da {url}") from exc

        raise ScidooClientError(f"Richiesta fallita su {url}: {last_exc}")

    def resolve_context(self, host: str, subproperty_name: str) -> BookingContext:
        """Resolve shopId, subPropertyId, adult guestTypeId, and pitch number map."""
        domain_payload = self._get_json(
            "dominio",
            params={"host": host},
            extra_headers={
                "origin": f"https://{host}",
                "referer": f"https://{host}/",
            },
        )
        if not isinstance(domain_payload, dict) or not domain_payload.get("shopId"):
            raise ScidooClientError(f"shopId mancante nella risposta /be/dominio: {domain_payload!r}")

        shop_id = str(domain_payload["shopId"])
        origin_headers = {
            "shop-id": shop_id,
            "origin": f"https://{host}",
            "referer": f"https://{host}/",
            "search-session-id": self._search_session_id,
        }

        prop_payload = self._get_json(
            "property",
            params={"shop-id": shop_id},
            extra_headers=origin_headers,
        )
        if not isinstance(prop_payload, dict):
            raise ScidooClientError("Risposta /be/property inattesa (atteso oggetto JSON).")

        subproperty_id = _find_subproperty_id(prop_payload.get("subProperties"), subproperty_name)
        adult_guest_type_id = _find_adult_guest_type_id(prop_payload.get("guestTypes"))

        room_names: dict[int, str] = {}
        for room in prop_payload.get("rooms") or []:
            if isinstance(room, dict) and room.get("id") is not None and room.get("name"):
                room_names[int(room["id"])] = str(room["name"]).strip()

        room_type_names: dict[int, str] = {}
        for rt in prop_payload.get("roomTypes") or []:
            if isinstance(rt, dict) and rt.get("id") is not None and rt.get("name"):
                room_type_names[int(rt["id"])] = str(rt["name"]).strip()

        return BookingContext(
            host=host,
            shop_id=shop_id,
            subproperty_id=subproperty_id,
            subproperty_name=subproperty_name,
            adult_guest_type_id=adult_guest_type_id,
            room_names=room_names,
            room_type_names=room_type_names,
        )

    def search_period(
        self,
        ctx: BookingContext,
        period: PeriodConfig,
        adults: int,
        categories_filter: tuple[str, ...] = (),
    ) -> list[CategoryAvailability]:
        """Query availability for a single check-in/check-out period."""
        params = {
            "checkin": period.checkin,
            "checkout": period.checkout,
            "propertySelectId": ctx.subproperty_id,
            "propertySelectMode": "property",
            "guestTypes[0][id]": ctx.adult_guest_type_id,
            "guestTypes[0][qty]": adults,
            "shop-id": ctx.shop_id,
        }
        headers = {
            "shop-id": ctx.shop_id,
            "origin": f"https://{ctx.host}",
            "referer": f"https://{ctx.host}/",
            "search-session-id": self._search_session_id,
        }
        payload = self._get_json("search", params=params, extra_headers=headers)
        return parse_search_results(
            payload=payload,
            period=period,
            room_names=ctx.room_names,
            room_type_names=ctx.room_type_names,
            categories_filter=categories_filter,
        )


def _find_subproperty_id(subproperties: Any, target_name: str) -> int:
    if not isinstance(subproperties, list):
        raise ScidooClientError("'subProperties' mancante o non valido in /be/property.")
    normalized = target_name.strip().casefold()
    for sp in subproperties:
        if isinstance(sp, dict) and str(sp.get("name", "")).strip().casefold() == normalized:
            return int(sp["id"])
    available_names = [str(sp.get("name", "")) for sp in subproperties if isinstance(sp, dict)]
    raise ScidooClientError(
        f"Sezione '{target_name}' non trovata in /be/property. Disponibili: {available_names}"
    )


def _find_adult_guest_type_id(guest_types: Any) -> int:
    if not isinstance(guest_types, list) or not guest_types:
        raise ScidooClientError("'guestTypes' mancante o vuoto in /be/property.")
    for gt in guest_types:
        if isinstance(gt, dict) and gt.get("mainGuest") is True:
            return int(gt["id"])
    for gt in guest_types:
        if isinstance(gt, dict) and str(gt.get("code", "")).strip().upper() == "A":
            return int(gt["id"])
    raise ScidooClientError("Tipo ospite adulto principale non trovato in /be/property.")


def parse_search_results(
    payload: Any,
    period: PeriodConfig,
    room_names: dict[int, str] | None = None,
    room_type_names: dict[int, str] | None = None,
    categories_filter: tuple[str, ...] = (),
) -> list[CategoryAvailability]:
    """Parse the /be/search JSON array into CategoryAvailability entries."""
    if not isinstance(payload, list):
        raise ScidooClientError(f"Risposta /be/search inattesa (attesa lista JSON, ricevuto {type(payload).__name__}).")

    normalized_filter = {name.strip().casefold() for name in categories_filter if name.strip()}
    room_names = room_names or {}
    room_type_names = room_type_names or {}
    results: list[CategoryAvailability] = []
    matched_filter_names: set[str] = set()
    seen_category_names: list[str] = []

    for item in payload:
        if not isinstance(item, dict):
            continue
        room_type_id = int(item.get("roomTypeId") or 0)
        category_name = str(
            item.get("roomTypeDescription") or room_type_names.get(room_type_id) or ""
        ).strip()
        if not category_name:
            continue
        seen_category_names.append(category_name)

        if normalized_filter:
            if category_name.casefold() not in normalized_filter:
                continue
            matched_filter_names.add(category_name.casefold())

        rooms_available = int(item.get("roomsAvailable") or 0)
        # Available items omit 'isAvailable'; unavailable items include 'isAvailable: false'.
        is_available = bool(
            item.get("isBookable", True)
            and item.get("isAvailable", True)
            and rooms_available > 0
        )

        raw_room_ids = item.get("roomsIds") or []
        pitch_numbers = tuple(
            room_names.get(int(rid), str(rid))
            for rid in raw_room_ids
            if isinstance(rid, (int, str)) and str(rid).isdigit()
        )

        min_price: float | None = None
        currency = "EUR"
        rates = item.get("room_rates") or []
        if isinstance(rates, list):
            prices: list[float] = []
            for rate in rates:
                if isinstance(rate, dict) and rate.get("totalPrice") is not None:
                    prices.append(float(rate["totalPrice"]))
                    if rate.get("currency"):
                        currency = str(rate["currency"])
            if prices:
                min_price = min(prices)

        results.append(
            CategoryAvailability(
                period=period,
                room_type_id=int(item.get("roomTypeId") or 0),
                category_name=category_name,
                available=is_available,
                rooms_available=rooms_available,
                pitch_numbers=pitch_numbers,
                min_price=min_price,
                currency=currency,
                unavailable_reason=item.get("unavailableReason"),
            )
        )

    if normalized_filter and len(matched_filter_names) != len(normalized_filter):
        missing = sorted(normalized_filter - matched_filter_names)
        raise ScidooClientError(
            f"Categorie configurate non trovate nella risposta /be/search: {missing}. "
            f"Categorie presenti: {sorted(seen_category_names)}"
        )

    return results
