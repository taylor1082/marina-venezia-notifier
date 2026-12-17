"""Configuration loading, validation, and date-tolerance/window expansion."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

MAX_EXPANDED_COMBINATIONS = 365


class ConfigError(ValueError):
    """Raised when the YAML configuration file is missing or invalid."""


@dataclass(frozen=True)
class PeriodConfig:
    """A configured stay period (exact/tolerant dates or a generic date window)."""

    name: str
    checkin: str
    checkout: str
    checkin_tolerance_days: int = 0
    checkout_tolerance_days: int = 0
    min_nights: int | None = None
    max_nights: int | None = None
    is_window: bool = False

    @property
    def key(self) -> str:
        """Stable identifier for an exact checkin..checkout span."""
        return f"{self.checkin}..{self.checkout}"

    @property
    def nights(self) -> int:
        """Number of nights for the base checkin/checkout dates."""
        return (date.fromisoformat(self.checkout) - date.fromisoformat(self.checkin)).days

    def expand(self) -> list[PeriodConfig]:
        """Expand this period into all concrete checkin/checkout combinations."""
        base_in = date.fromisoformat(self.checkin)
        base_out = date.fromisoformat(self.checkout)

        if self.is_window:
            return self._expand_window(base_in, base_out)
        return self._expand_tolerance(base_in, base_out)

    def _expand_window(self, window_start: date, window_end: date) -> list[PeriodConfig]:
        total_days = (window_end - window_start).days
        candidates: list[tuple[int, date, date]] = []
        for start_offset in range(total_days):
            c_in = window_start + timedelta(days=start_offset)
            for end_offset in range(start_offset + 1, total_days + 1):
                c_out = window_start + timedelta(days=end_offset)
                nights = end_offset - start_offset
                if not self._matches_nights(nights):
                    continue
                candidates.append((nights, c_in, c_out))

        # Sort longest stays first, then earliest check-in.
        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
        return [
            PeriodConfig(name=self.name, checkin=c_in.isoformat(), checkout=c_out.isoformat())
            for _, c_in, c_out in candidates
        ]

    def _expand_tolerance(self, base_in: date, base_out: date) -> list[PeriodConfig]:
        candidates: list[tuple[int, date, date]] = []
        for d_in in range(-self.checkin_tolerance_days, self.checkin_tolerance_days + 1):
            c_in = base_in + timedelta(days=d_in)
            for d_out in range(-self.checkout_tolerance_days, self.checkout_tolerance_days + 1):
                c_out = base_out + timedelta(days=d_out)
                nights = (c_out - c_in).days
                if nights <= 0 or not self._matches_nights(nights):
                    continue
                # Sort closest to target dates first, then chronologically.
                distance = abs(d_in) + abs(d_out)
                candidates.append((distance, c_in, c_out))

        candidates.sort(key=lambda item: (item[0], item[1], item[2]))
        return [
            PeriodConfig(name=self.name, checkin=c_in.isoformat(), checkout=c_out.isoformat())
            for _, c_in, c_out in candidates
        ]

    def _matches_nights(self, nights: int) -> bool:
        if self.min_nights is not None and nights < self.min_nights:
            return False
        if self.max_nights is not None and nights > self.max_nights:
            return False
        return True


@dataclass(frozen=True)
class NotificationConfig:
    """Rules controlling Telegram notifications and error alerts."""

    notify_on_available: bool = True
    notify_on_sold_out: bool = True
    error_alert_threshold: int = 3


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    booking_host: str
    subproperty_name: str
    adults: int
    categories: tuple[str, ...]
    periods: tuple[PeriodConfig, ...]
    notifications: NotificationConfig
    app_version: str = "1.0.2"


def _parse_iso_date(raw: Any, field_name: str) -> date:
    if not isinstance(raw, str):
        raise ConfigError(f"'{field_name}' deve essere una stringa YYYY-MM-DD.")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"'{field_name}' non è una data valida (atteso YYYY-MM-DD): {raw!r}") from exc


def _parse_non_negative_int(raw: Any, field_name: str, default: int = 0) -> int:
    if raw is None:
        return default
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        raise ConfigError(f"'{field_name}' deve essere un intero >= 0.")
    return raw


def _parse_optional_positive_int(raw: Any, field_name: str) -> int | None:
    if raw is None:
        return None
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 1:
        raise ConfigError(f"'{field_name}' deve essere un intero >= 1.")
    return raw


def expand_periods(periods: tuple[PeriodConfig, ...]) -> list[PeriodConfig]:
    """Expand all configured periods while deduplicating identical date pairs."""
    expanded: list[PeriodConfig] = []
    seen_keys: set[str] = set()
    for period in periods:
        for concrete in period.expand():
            if concrete.key in seen_keys:
                continue
            seen_keys.add(concrete.key)
            expanded.append(concrete)
    return expanded


def _parse_period_entry(entry: dict[str, Any], idx: int) -> PeriodConfig:
    has_window = "window_start" in entry or "window_end" in entry
    has_exact = "checkin" in entry or "checkout" in entry
    if has_window and has_exact:
        raise ConfigError(
            f"Nel periodo #{idx + 1}, non puoi mescolare 'window_start/window_end' con 'checkin/checkout'."
        )

    min_nights = _parse_optional_positive_int(entry.get("min_nights"), f"periods[{idx}].min_nights")
    max_nights = _parse_optional_positive_int(entry.get("max_nights"), f"periods[{idx}].max_nights")
    if min_nights is not None and max_nights is not None and max_nights < min_nights:
        raise ConfigError(f"Nel periodo #{idx + 1}, 'max_nights' deve essere >= 'min_nights'.")

    if has_window:
        if any(k in entry for k in ("tolerance_days", "checkin_tolerance_days", "checkout_tolerance_days")):
            raise ConfigError(
                f"Nel periodo #{idx + 1}, 'tolerance_days' non si usa insieme a 'window_start/window_end'."
            )
        start_d = _parse_iso_date(entry.get("window_start"), f"periods[{idx}].window_start")
        end_d = _parse_iso_date(entry.get("window_end"), f"periods[{idx}].window_end")
        if end_d <= start_d:
            raise ConfigError(
                f"Nel periodo #{idx + 1}, 'window_end' ({end_d}) deve essere successivo a 'window_start' ({start_d})."
            )
        name = str(entry.get("name") or f"Finestra {start_d.isoformat()} -> {end_d.isoformat()}").strip()
        period = PeriodConfig(
            name=name,
            checkin=start_d.isoformat(),
            checkout=end_d.isoformat(),
            min_nights=min_nights,
            max_nights=max_nights,
            is_window=True,
        )
    else:
        checkin_d = _parse_iso_date(entry.get("checkin"), f"periods[{idx}].checkin")
        checkout_d = _parse_iso_date(entry.get("checkout"), f"periods[{idx}].checkout")
        if checkout_d <= checkin_d:
            raise ConfigError(
                f"Nel periodo #{idx + 1}, 'checkout' ({checkout_d}) deve essere successivo a 'checkin' ({checkin_d})."
            )
        base_tol = _parse_non_negative_int(entry.get("tolerance_days"), f"periods[{idx}].tolerance_days", 0)
        in_tol = _parse_non_negative_int(
            entry.get("checkin_tolerance_days"), f"periods[{idx}].checkin_tolerance_days", base_tol
        )
        out_tol = _parse_non_negative_int(
            entry.get("checkout_tolerance_days"), f"periods[{idx}].checkout_tolerance_days", base_tol
        )
        name = str(entry.get("name") or f"{checkin_d.isoformat()} -> {checkout_d.isoformat()}").strip()
        period = PeriodConfig(
            name=name,
            checkin=checkin_d.isoformat(),
            checkout=checkout_d.isoformat(),
            checkin_tolerance_days=in_tol,
            checkout_tolerance_days=out_tol,
            min_nights=min_nights,
            max_nights=max_nights,
            is_window=False,
        )

    if not period.expand():
        raise ConfigError(
            f"Il periodo #{idx + 1} ('{period.name}') non produce alcuna combinazione valida con i filtri min/max_nights."
        )
    return period


def load_config(path: Path) -> AppConfig:
    """Load and validate configuration from a YAML file."""
    if not path.exists():
        raise ConfigError(f"File di configurazione non trovato: {path}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Errore di sintassi YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("Il file di configurazione deve contenere un oggetto YAML.")

    booking_host = str(raw.get("booking_host", "booking.marinadivenezia.it")).strip()
    if not booking_host:
        raise ConfigError("'booking_host' non può essere vuoto.")

    app_version = str(raw.get("app_version", "1.0.2")).strip()
    if not app_version:
        raise ConfigError("'app_version' non può essere vuoto.")

    subproperty_name = str(raw.get("subproperty_name", "Piazzole")).strip()
    if not subproperty_name:
        raise ConfigError("'subproperty_name' non può essere vuoto.")

    adults = raw.get("adults", 2)
    if not isinstance(adults, int) or isinstance(adults, bool) or adults < 1:
        raise ConfigError("'adults' deve essere un numero intero >= 1.")

    raw_categories = raw.get("categories") or []
    if not isinstance(raw_categories, list):
        raise ConfigError("'categories' deve essere una lista di nomi di categoria.")
    categories = tuple(str(item).strip() for item in raw_categories if str(item).strip())

    raw_periods = raw.get("periods")
    if not isinstance(raw_periods, list) or not raw_periods:
        raise ConfigError("'periods' deve contenere almeno un periodo.")

    periods: list[PeriodConfig] = []
    seen_keys: set[str] = set()
    for idx, entry in enumerate(raw_periods):
        if not isinstance(entry, dict):
            raise ConfigError(f"Il periodo #{idx + 1} deve essere un oggetto YAML.")
        period = _parse_period_entry(entry, idx)
        unique_key = f"{'window' if period.is_window else 'period'}:{period.key}"
        if unique_key in seen_keys:
            raise ConfigError(f"Periodo duplicato in config.yaml: {period.key}")
        seen_keys.add(unique_key)
        periods.append(period)

    expanded_count = len(expand_periods(tuple(periods)))
    if expanded_count > MAX_EXPANDED_COMBINATIONS:
        raise ConfigError(
            f"Configurazione troppo ampia: genera {expanded_count} combinazioni di date "
            f"(limite massimo: {MAX_EXPANDED_COMBINATIONS}). Aumenta 'min_nights' o restringi la finestra."
        )

    raw_notif = raw.get("notifications") or {}
    if not isinstance(raw_notif, dict):
        raise ConfigError("'notifications' deve essere un oggetto YAML.")

    threshold = raw_notif.get("error_alert_threshold", 3)
    if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold < 1:
        raise ConfigError("'notifications.error_alert_threshold' deve essere un intero >= 1.")

    notifications = NotificationConfig(
        notify_on_available=bool(raw_notif.get("notify_on_available", True)),
        notify_on_sold_out=bool(raw_notif.get("notify_on_sold_out", True)),
        error_alert_threshold=threshold,
    )

    return AppConfig(
        booking_host=booking_host,
        subproperty_name=subproperty_name,
        adults=adults,
        categories=categories,
        periods=tuple(periods),
        notifications=notifications,
        app_version=app_version,
    )
