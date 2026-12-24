"""HTTP client for the Scidoo booking backend used by booking.marinadivenezia.it."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any
import uuid

import requests

from .config import PeriodConfig

SCIDOO_API_BASE = "https://api.scidoo.com/be"
DEFAULT_APP_VERSION = "1.0.3"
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
    subproperty_room_types: dict[str, tuple[int, str]] = field(default_factory=dict)
    sector_id: int | None = None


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
        app_version: str = DEFAULT_APP_VERSION,
    ) -> None:
        self._session = session or requests.Session()
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff_seconds
        self._app_version = app_version.strip() or DEFAULT_APP_VERSION
        self._search_session_id = str(uuid.uuid4())

    @property
    def app_version(self) -> str:
        """Current X-AppVersion value used for Scidoo API requests."""
        return self._app_version

    def _get_json(
        self,
        endpoint: str,
        params: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
        allow_version_bump: bool = True,
    ) -> Any:
        url = f"{SCIDOO_API_BASE}/{endpoint.lstrip('/')}"
        headers = {
            "accept": "application/json, text/plain, */*",
            "language": "it",
            "user-agent": DEFAULT_USER_AGENT,
            "x-appversion": self._app_version,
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
                if response.status_code == 422 and "client_obsolete" in snippet:
                    if allow_version_bump:
                        upgraded = self._try_bump_app_version(endpoint, params, extra_headers)
                        if upgraded is not None:
                            return upgraded
                    raise ScidooClientError(
                        f"HTTP 422 su {url} (client_obsolete: aggiorna 'app_version' in config.yaml, "
                        f"valore attuale '{self._app_version}'): {snippet}"
                    )
                raise ScidooClientError(f"HTTP {response.status_code} su {url}: {snippet}")

            try:
                return response.json()
            except ValueError as exc:
                raise ScidooClientError(f"Risposta JSON non valida da {url}") from exc

        raise ScidooClientError(f"Richiesta fallita su {url}: {last_exc}")

    def _try_bump_app_version(
        self,
        endpoint: str,
        params: dict[str, Any],
        extra_headers: dict[str, str] | None,
    ) -> Any | None:
        """Probe next semver candidates when Scidoo rejects X-AppVersion with client_obsolete."""
        original = self._app_version
        for candidate in next_app_versions(original):
            self._app_version = candidate
            try:
                result = self._get_json(endpoint, params, extra_headers=extra_headers, allow_version_bump=False)
                print(f"[INFO] Scidoo x-appversion aggiornato automaticamente: {original} -> {candidate}")
                return result
            except ScidooClientError as exc:
                if "client_obsolete" in str(exc):
                    continue
                self._app_version = original
                raise
        self._app_version = original
        return None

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
        subproperty_room_types: dict[str, tuple[int, str]] = {}
        for rt in prop_payload.get("roomTypes") or []:
            if isinstance(rt, dict) and rt.get("id") is not None and rt.get("name"):
                rt_id = int(rt["id"])
                rt_name = str(rt["name"]).strip()
                room_type_names[rt_id] = rt_name
                if rt.get("subPropertyId") == subproperty_id:
                    subproperty_room_types[rt_name.casefold()] = (rt_id, rt_name)

        sector_id = _find_sector_id(prop_payload.get("sectors"))

        return BookingContext(
            host=host,
            shop_id=shop_id,
            subproperty_id=subproperty_id,
            subproperty_name=subproperty_name,
            adult_guest_type_id=adult_guest_type_id,
            room_names=room_names,
            room_type_names=room_type_names,
            subproperty_room_types=subproperty_room_types,
            sector_id=sector_id,
        )

    def search_period(
        self,
        ctx: BookingContext,
        period: PeriodConfig,
        adults: int,
        categories_filter: tuple[str, ...] = (),
    ) -> list[CategoryAvailability]:
        """Query availability for a single check-in/check-out period."""
        params: dict[str, Any] = {
            "checkin": period.checkin,
            "checkout": period.checkout,
            "propertySelectId": ctx.subproperty_id,
            "propertySelectMode": "property",
            "guestTypes[0][id]": ctx.adult_guest_type_id,
            "guestTypes[0][qty]": adults,
            "shop-id": ctx.shop_id,
        }
        if ctx.sector_id is not None:
            params["sectorId"] = ctx.sector_id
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
            subproperty_room_types=ctx.subproperty_room_types or None,
            categories_filter=categories_filter,
        )


def parse_semver(version: str) -> tuple[int, int, int] | None:
    """Parse a 'major.minor.patch' string into a tuple of ints, or None if non-semver."""
    parts = version.strip().split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def pick_newer_app_version(v1: str | None, v2: str | None) -> str:
    """Return the higher semver version among two optional version strings."""
    candidates = [v.strip() for v in (v1, v2) if v and v.strip()]
    if not candidates:
        return DEFAULT_APP_VERSION
    if len(candidates) == 1:
        return candidates[0]
    p1, p2 = parse_semver(candidates[0]), parse_semver(candidates[1])
    if p1 is not None and p2 is not None:
        return candidates[0] if p1 >= p2 else candidates[1]
    return candidates[0]


def next_app_versions(current: str) -> list[str]:
    """Generate likely next semver values after a client_obsolete error."""
    parsed = parse_semver(current)
    if parsed is None:
        return []
    major, minor, patch = parsed
    return [
        f"{major}.{minor}.{patch + step}" for step in range(1, 6)
    ] + [
        f"{major}.{minor + 1}.0",
        f"{major}.{minor + 2}.0",
        f"{major + 1}.0.0",
    ]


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


def _find_sector_id(sectors: Any) -> int | None:
    if not isinstance(sectors, list):
        return None
    for sector in sectors:
        if isinstance(sector, dict) and sector.get("checkSearch") and sector.get("stay") and sector.get("id") is not None:
            return int(sector["id"])
    return None


def parse_search_results(
    payload: Any,
    period: PeriodConfig,
    room_names: dict[int, str] | None = None,
    room_type_names: dict[int, str] | None = None,
    subproperty_room_types: dict[str, tuple[int, str]] | None = None,
    categories_filter: tuple[str, ...] = (),
) -> list[CategoryAvailability]:
    """Parse the /be/search JSON array into CategoryAvailability entries.

    Scidoo may omit sold-out categories from /be/search (returning [] when all
    categories are full). When subproperty_room_types is provided, configured or
    known categories omitted from /be/search are emitted as unavailable.
    """
    if not isinstance(payload, list):
        raise ScidooClientError(f"Risposta /be/search inattesa (attesa lista JSON, ricevuto {type(payload).__name__}).")

    room_names = room_names or {}
    room_type_names = room_type_names or {}

    if subproperty_room_types is not None and categories_filter:
        missing = sorted(
            name.strip().casefold()
            for name in categories_filter
            if name.strip() and name.strip().casefold() not in subproperty_room_types
        )
        if missing:
            available_names = sorted(display for _, display in subproperty_room_types.values())
            raise ScidooClientError(
                f"Categorie configurate non trovate in /be/property: {missing}. "
                f"Categorie disponibili: {available_names}"
            )

    parsed_by_key: dict[str, CategoryAvailability] = {}
    parsed_order: list[str] = []

    for item in payload:
        if not isinstance(item, dict):
            continue
        room_type_id = int(item.get("roomTypeId") or 0)
        category_name = str(
            item.get("roomTypeDescription") or room_type_names.get(room_type_id) or ""
        ).strip()
        if not category_name:
            continue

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

        key = category_name.casefold()
        parsed_by_key[key] = CategoryAvailability(
            period=period,
            room_type_id=room_type_id,
            category_name=category_name,
            available=is_available,
            rooms_available=rooms_available,
            pitch_numbers=pitch_numbers,
            min_price=min_price,
            currency=currency,
            unavailable_reason=item.get("unavailableReason"),
        )
        parsed_order.append(key)

    if categories_filter:
        if subproperty_room_types is None:
            missing = sorted(
                name.strip().casefold()
                for name in categories_filter
                if name.strip() and name.strip().casefold() not in parsed_by_key
            )
            if missing:
                raise ScidooClientError(
                    f"Categorie configurate non trovate nella risposta /be/search: {missing}. "
                    f"Categorie presenti: {sorted(v.category_name for v in parsed_by_key.values())}"
                )
            return [parsed_by_key[name.strip().casefold()] for name in categories_filter if name.strip()]

        results: list[CategoryAvailability] = []
        for raw_name in categories_filter:
            clean_name = raw_name.strip()
            if not clean_name:
                continue
            key = clean_name.casefold()
            if key in parsed_by_key:
                results.append(parsed_by_key[key])
            else:
                rt_id, rt_name = subproperty_room_types[key]
                results.append(
                    CategoryAvailability(
                        period=period,
                        room_type_id=rt_id,
                        category_name=rt_name,
                        available=False,
                        rooms_available=0,
                        pitch_numbers=(),
                        min_price=None,
                        currency="EUR",
                        unavailable_reason="unavailable",
                    )
                )
        return results

    if subproperty_room_types is None:
        return [parsed_by_key[key] for key in parsed_order]

    # When no category filter is configured, include returned categories plus any omitted ones as unavailable.
    results = [parsed_by_key[key] for key in parsed_order]
    for key, (rt_id, rt_name) in subproperty_room_types.items():
        if key not in parsed_by_key:
            results.append(
                CategoryAvailability(
                    period=period,
                    room_type_id=rt_id,
                    category_name=rt_name,
                    available=False,
                    rooms_available=0,
                    pitch_numbers=(),
                    min_price=None,
                    currency="EUR",
                    unavailable_reason="unavailable",
                )
            )
    return results
