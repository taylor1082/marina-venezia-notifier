"""CLI runner coordinating checks, state updates, and Telegram notifications."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .config import ConfigError, expand_periods, load_config
from .scidoo_client import (
    CategoryAvailability,
    ScidooClient,
    ScidooClientError,
    pick_newer_app_version,
)
from .state import MonitorState, evaluate_transitions
from .telegram import (
    TelegramError,
    TelegramNotifier,
    format_error_alert,
    format_grouped_transition_messages,
    format_recovery_alert,
)


def run_check(
    config_path: Path,
    state_path: Path,
    dry_run: bool = False,
    client: ScidooClient | None = None,
    notifier: TelegramNotifier | None = None,
) -> int:
    """Execute one availability check cycle. Returns process exit code."""
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"[ERRORE CONFIGURAZIONE] {exc}", file=sys.stderr)
        return 2

    concrete_periods = expand_periods(config.periods)
    state = MonitorState.load(state_path)
    effective_app_version = pick_newer_app_version(config.app_version, state.app_version)
    scidoo = client or ScidooClient(app_version=effective_app_version)

    if not dry_run and notifier is None:
        try:
            notifier = TelegramNotifier.from_env()
        except TelegramError as exc:
            print(f"[ERRORE TELEGRAM] {exc}", file=sys.stderr)
            return 2

    all_observations: list[CategoryAvailability] = []
    try:
        ctx = scidoo.resolve_context(config.booking_host, config.subproperty_name)
        for period in concrete_periods:
            observations = scidoo.search_period(
                ctx=ctx,
                period=period,
                adults=config.adults,
                categories_filter=config.categories,
            )
            all_observations.extend(observations)
    except ScidooClientError as exc:
        error_msg = str(exc)
        print(f"[ERRORE API] {error_msg}", file=sys.stderr)
        state.consecutive_errors += 1
        state.last_error = error_msg

        if (
            not dry_run
            and notifier is not None
            and state.consecutive_errors >= config.notifications.error_alert_threshold
            and not state.error_alert_sent
        ):
            try:
                notifier.send_html(format_error_alert(state.consecutive_errors, error_msg))
                state.error_alert_sent = True
                print("[TELEGRAM] Inviato avviso di errore persistente.")
            except TelegramError as tg_exc:
                print(f"[ERRORE TELEGRAM] Impossibile inviare avviso errore: {tg_exc}", file=sys.stderr)

        if not dry_run:
            state.save(state_path)
        return 1

    # Check succeeded
    for obs in all_observations:
        status_label = f"DISPONIBILE ({obs.rooms_available})" if obs.available else "ESAURITA"
        price_label = f"€ {obs.min_price:.2f}" if obs.min_price is not None else "-"
        print(f"[{obs.period.name} | {obs.period.checkin}..{obs.period.checkout}] {obs.category_name}: {status_label} | {price_label}")

    was_in_error_alert = state.error_alert_sent
    state.consecutive_errors = 0
    state.error_alert_sent = False
    state.last_error = None
    if hasattr(scidoo, "app_version") and isinstance(scidoo.app_version, str):
        state.app_version = scidoo.app_version

    events = evaluate_transitions(
        state=state,
        observations=all_observations,
        notifications=config.notifications,
    )
    messages = format_grouped_transition_messages(
        events,
        config.booking_host,
        config.adults,
        subproperty_id=ctx.subproperty_id,
    )

    if dry_run:
        print(f"[DRY-RUN] Combinazioni controllate: {len(concrete_periods)} | Transizioni rilevate: {len(events)} | Messaggi: {len(messages)}")
        for msg in messages:
            print("--- MESSAGGIO TELEGRAM ---")
            print(msg)
        return 0

    assert notifier is not None
    if was_in_error_alert:
        try:
            notifier.send_html(format_recovery_alert())
        except TelegramError as tg_exc:
            print(f"[AVVISO TELEGRAM] Impossibile inviare notifica di ripristino: {tg_exc}", file=sys.stderr)

    for msg in messages:
        notifier.send_html(msg)
        print(f"[TELEGRAM] Messaggio inviato ({len(msg)} caratteri).")

    state.save(state_path)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Monitoraggio piazzole Marina di Venezia")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"), help="Percorso del file config.yaml")
    parser.add_argument("--state", type=Path, default=Path(".state/state.json"), help="Percorso del file state.json")
    parser.add_argument("--dry-run", action="store_true", help="Esegue i controlli senza inviare messaggi né salvare stato")
    parser.add_argument("--test-telegram", action="store_true", help="Invia un messaggio di test su Telegram ed esce")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.test_telegram:
        try:
            notifier = TelegramNotifier.from_env()
            notifier.send_html("🧪 <b>Test notifiche Marina di Venezia</b>\nCollegamento Telegram configurato correttamente!")
            print("[OK] Messaggio di test inviato su Telegram.")
            return 0
        except TelegramError as exc:
            print(f"[ERRORE TELEGRAM] {exc}", file=sys.stderr)
            return 2

    return run_check(config_path=args.config, state_path=args.state, dry_run=args.dry_run)
