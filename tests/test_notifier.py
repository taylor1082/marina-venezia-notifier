"""Unit tests for marina_notifier."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from marina_notifier.config import (
    ConfigError,
    NotificationConfig,
    PeriodConfig,
    expand_periods,
    load_config,
)
from marina_notifier.runner import run_check
from marina_notifier.scidoo_client import (
    BookingContext,
    CategoryAvailability,
    ScidooClientError,
    parse_search_results,
)
from marina_notifier.state import MonitorState, TransitionEvent, evaluate_transitions
from marina_notifier.telegram import (
    format_grouped_transition_messages,
    format_transition_message,
)


SAMPLE_SEARCH_PAYLOAD = [
    {
        "roomTypeId": 22558,
        "roomTypeDescription": "Piazzola ADRIA",
        "isBookable": True,
        "roomsAvailable": 2,
        "roomsIds": [134748, 134766],
        "room_rates": [{"totalPrice": 590.0, "currency": "EUR"}],
    },
    {
        "roomTypeId": 22560,
        "roomTypeDescription": "Piazzola ALMAR",
        "isBookable": True,
        "isAvailable": False,
        "unavailableReason": "full",
        "roomsAvailable": 0,
        "roomsIds": [],
        "room_rates": [],
    },
]


class ConfigTests(unittest.TestCase):
    def test_load_valid_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
booking_host: booking.marinadivenezia.it
subproperty_name: Piazzole
adults: 2
categories:
  - Piazzola ALMAR
periods:
  - name: Agosto
    checkin: "2027-08-09"
    checkout: "2027-08-19"
    checkin_tolerance_days: 2
    checkout_tolerance_days: 2
notifications:
  notify_on_available: true
  notify_on_sold_out: false
  error_alert_threshold: 4
""",
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            self.assertEqual(cfg.adults, 2)
            self.assertEqual(cfg.categories, ("Piazzola ALMAR",))
            self.assertEqual(len(cfg.periods), 1)
            self.assertEqual(cfg.periods[0].key, "2027-08-09..2027-08-19")
            self.assertEqual(len(expand_periods(cfg.periods)), 25)
            self.assertFalse(cfg.notifications.notify_on_sold_out)
            self.assertEqual(cfg.notifications.error_alert_threshold, 4)

    def test_tolerance_expansion_with_min_max_nights_and_dedup(self) -> None:
        p1 = PeriodConfig(
            name="Agosto",
            checkin="2027-08-09",
            checkout="2027-08-19",
            checkin_tolerance_days=2,
            checkout_tolerance_days=2,
            min_nights=10,
            max_nights=10,
        )
        expanded = p1.expand()
        # Only exact 10-night combinations within 7..11 in and 17..21 out: 5 combinations
        self.assertEqual(
            [(p.checkin, p.checkout) for p in expanded],
            [
                ("2027-08-09", "2027-08-19"),
                ("2027-08-08", "2027-08-18"),
                ("2027-08-10", "2027-08-20"),
                ("2027-08-07", "2027-08-17"),
                ("2027-08-11", "2027-08-21"),
            ],
        )
        p_dup = PeriodConfig(name="Exact", checkin="2027-08-09", checkout="2027-08-19")
        self.assertEqual(len(expand_periods((p1, p_dup))), 5)

    def test_window_expansion_min_nights_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
categories:
  - Piazzola ALMAR
periods:
  - name: Agosto finestra
    window_start: "2027-08-09"
    window_end: "2027-08-21"
    min_nights: 8
""",
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            expanded = expand_periods(cfg.periods)
            # Between 9 and 21 Aug with >= 8 nights: 5 + 4 + 3 + 2 + 1 = 15 combinations
            self.assertEqual(len(expanded), 15)
            # Sorted longest stay first (12 nights: 09..21)
            self.assertEqual((expanded[0].checkin, expanded[0].checkout), ("2027-08-09", "2027-08-21"))
            self.assertTrue(all(p.nights >= 8 for p in expanded))

            # Reject mixing window and tolerance fields
            bad_path = Path(tmp) / "bad.yaml"
            bad_path.write_text(
                """
periods:
  - window_start: "2027-08-09"
    window_end: "2027-08-21"
    checkin: "2027-08-10"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(bad_path)

    def test_rejects_checkout_before_checkin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
periods:
  - checkin: "2027-07-17"
    checkout: "2027-07-10"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)


class ScidooParserTests(unittest.TestCase):
    def test_parses_available_and_unavailable_items(self) -> None:
        period = PeriodConfig(name="Luglio", checkin="2027-07-10", checkout="2027-07-17")
        room_names = {134748: "3158", 134766: "3176"}
        results = parse_search_results(SAMPLE_SEARCH_PAYLOAD, period=period, room_names=room_names)

        self.assertEqual(len(results), 2)
        adria, almar = results
        self.assertTrue(adria.available)
        self.assertEqual(adria.rooms_available, 2)
        self.assertEqual(adria.pitch_numbers, ("3158", "3176"))
        self.assertEqual(adria.min_price, 590.0)

        self.assertFalse(almar.available)
        self.assertEqual(almar.rooms_available, 0)
        self.assertEqual(almar.unavailable_reason, "full")

    def test_filters_categories_and_errors_on_unknown(self) -> None:
        period = PeriodConfig(name="Luglio", checkin="2027-07-10", checkout="2027-07-17")
        filtered = parse_search_results(
            SAMPLE_SEARCH_PAYLOAD,
            period=period,
            categories_filter=("piazzola almar",),
        )
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].category_name, "Piazzola ALMAR")

        with self.assertRaises(ScidooClientError):
            parse_search_results(
                SAMPLE_SEARCH_PAYLOAD,
                period=period,
                categories_filter=("Piazzola INESISTENTE",),
            )

    def test_resolves_category_name_from_property_when_description_omitted(self) -> None:
        period = PeriodConfig(name="Agosto", checkin="2027-08-09", checkout="2027-08-21")
        slim_payload = [
            {
                "roomTypeId": 22560,
                "isBookable": True,
                "isAvailable": False,
                "unavailableReason": "full",
                "roomsAvailable": 0,
                "roomsIds": [],
                "room_rates": [],
            }
        ]
        results = parse_search_results(
            slim_payload,
            period=period,
            room_type_names={22560: "Piazzola ALMAR"},
            categories_filter=("Piazzola ALMAR",),
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].category_name, "Piazzola ALMAR")
        self.assertFalse(results[0].available)

    def test_client_sends_app_version_header(self) -> None:
        from marina_notifier.scidoo_client import ScidooClient

        session = MagicMock()
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"shopId": "shop-1"}
        session.get.return_value = response

        client = ScidooClient(session=session, app_version="1.0.3")
        client._get_json("dominio", {"host": "booking.marinadivenezia.it"})
        sent_headers = session.get.call_args.kwargs["headers"]
        self.assertEqual(sent_headers["x-appversion"], "1.0.3")
        self.assertNotIn("user-agent", sent_headers)

    def test_client_auto_bumps_app_version_on_client_obsolete(self) -> None:
        from marina_notifier.scidoo_client import ScidooClient

        obsolete = MagicMock()
        obsolete.status_code = 422
        obsolete.text = '{"error":"client_obsolete"}'

        ok = MagicMock()
        ok.status_code = 200
        ok.json.return_value = {"shopId": "shop-1"}

        session = MagicMock()
        session.get.side_effect = [obsolete, ok]

        client = ScidooClient(session=session, app_version="1.0.2")
        result = client._get_json("dominio", {"host": "booking.marinadivenezia.it"})
        self.assertEqual(result, {"shopId": "shop-1"})
        self.assertEqual(client.app_version, "1.0.3")

    def test_omitted_categories_treated_as_unavailable_when_property_map_known(self) -> None:
        period = PeriodConfig(name="Agosto", checkin="2027-08-13", checkout="2027-08-21")
        subproperty_map = {
            "piazzola adria": (22558, "Piazzola ADRIA"),
            "piazzola almar": (22560, "Piazzola ALMAR"),
            "piazzola alba": (22559, "Piazzola ALBA"),
        }
        # /be/search only returns ALBA as available and omits ADRIA & ALMAR
        search_payload = [
            {
                "roomTypeId": 22559,
                "isBookable": True,
                "roomsAvailable": 1,
                "roomsIds": [134469],
                "room_rates": [{"totalPrice": 654.0, "currency": "EUR"}],
            }
        ]
        results = parse_search_results(
            search_payload,
            period=period,
            room_type_names={22558: "Piazzola ADRIA", 22559: "Piazzola ALBA", 22560: "Piazzola ALMAR"},
            subproperty_room_types=subproperty_map,
            categories_filter=("Piazzola ALMAR", "Piazzola ADRIA"),
        )
        self.assertEqual([(r.category_name, r.available, r.rooms_available) for r in results], [
            ("Piazzola ALMAR", False, 0),
            ("Piazzola ADRIA", False, 0),
        ])

        with self.assertRaises(ScidooClientError):
            parse_search_results(
                search_payload,
                period=period,
                subproperty_room_types=subproperty_map,
                categories_filter=("Piazzola INESISTENTE",),
            )


class StateAndRunnerTests(unittest.TestCase):
    def _obs(
        self,
        available: bool,
        rooms: int = 1,
        checkin: str = "2027-07-10",
        checkout: str = "2027-07-17",
    ) -> CategoryAvailability:
        return CategoryAvailability(
            period=PeriodConfig(name="Luglio", checkin=checkin, checkout=checkout),
            room_type_id=22560,
            category_name="Piazzola ALMAR",
            available=available,
            rooms_available=rooms if available else 0,
            pitch_numbers=("4101",) if available else (),
            min_price=620.0 if available else None,
            currency="EUR",
            unavailable_reason=None if available else "full",
        )

    def test_transitions_without_spam(self) -> None:
        state = MonitorState()
        notif = NotificationConfig(notify_on_available=True, notify_on_sold_out=True)

        self.assertEqual(evaluate_transitions(state, [self._obs(False)], notif), [])
        self.assertEqual(evaluate_transitions(state, [self._obs(False)], notif), [])
        ev1 = evaluate_transitions(state, [self._obs(True, rooms=2)], notif)
        self.assertEqual(len(ev1), 1)
        self.assertEqual(ev1[0].kind, "became_available")
        self.assertEqual(evaluate_transitions(state, [self._obs(True, rooms=5)], notif), [])
        ev2 = evaluate_transitions(state, [self._obs(False)], notif)
        self.assertEqual(len(ev2), 1)
        self.assertEqual(ev2[0].kind, "became_sold_out")

    def test_error_threshold_alerts_once_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            state_path = Path(tmp) / "state.json"
            cfg_path.write_text(
                """
categories: ["Piazzola ALMAR"]
periods:
  - name: Luglio
    checkin: "2027-07-10"
    checkout: "2027-07-17"
notifications:
  error_alert_threshold: 3
""",
                encoding="utf-8",
            )

            failing_client = MagicMock()
            failing_client.resolve_context.side_effect = ScidooClientError("Timeout")
            notifier = MagicMock()

            self.assertEqual(run_check(cfg_path, state_path, client=failing_client, notifier=notifier), 1)
            self.assertEqual(run_check(cfg_path, state_path, client=failing_client, notifier=notifier), 1)
            notifier.send_html.assert_not_called()

            self.assertEqual(run_check(cfg_path, state_path, client=failing_client, notifier=notifier), 1)
            self.assertEqual(notifier.send_html.call_count, 1)

            self.assertEqual(run_check(cfg_path, state_path, client=failing_client, notifier=notifier), 1)
            self.assertEqual(notifier.send_html.call_count, 1)

            ok_client = MagicMock()
            ok_client.resolve_context.return_value = BookingContext(
                host="booking.marinadivenezia.it",
                shop_id="shop",
                subproperty_id=1970,
                subproperty_name="Piazzole",
                adult_guest_type_id=8494,
                room_names={},
            )
            ok_client.search_period.return_value = [self._obs(False)]

            self.assertEqual(run_check(cfg_path, state_path, client=ok_client, notifier=notifier), 0)
            self.assertEqual(notifier.send_html.call_count, 2)
            self.assertIn("ripristinato", notifier.send_html.call_args[0][0])

    def test_telegram_message_escaping_and_grouped_formatting(self) -> None:
        obs1 = self._obs(True, rooms=1, checkin="2027-08-09", checkout="2027-08-19")
        obs2 = self._obs(True, rooms=2, checkin="2027-08-08", checkout="2027-08-18")

        single_msg = format_transition_message(
            TransitionEvent(kind="became_available", availability=obs1),
            host="booking.marinadivenezia.it",
            adults=2,
        )
        self.assertIn("Piazzola ALMAR", single_msg)
        self.assertIn(
            "https://booking.marinadivenezia.it/?lang=it&amp;subproperty-id=1970&amp;checkin=2027-08-09&amp;checkout=2027-08-19",
            single_msg,
        )
        self.assertIn("4101", single_msg)

        grouped = format_grouped_transition_messages(
            [
                TransitionEvent(kind="became_available", availability=obs1),
                TransitionEvent(kind="became_available", availability=obs2),
            ],
            host="booking.marinadivenezia.it",
            adults=2,
        )
        self.assertEqual(len(grouped), 1)
        self.assertIn("2 combinazioni", grouped[0])
        self.assertIn("2027-08-09 → 2027-08-19", grouped[0])
        self.assertIn("2027-08-08 → 2027-08-18", grouped[0])


if __name__ == "__main__":
    unittest.main()
