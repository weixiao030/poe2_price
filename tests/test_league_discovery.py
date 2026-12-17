import importlib.util
import sys
import unittest
from pathlib import Path


MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "物价补丁"
    / "tools"
    / "price_sources"
    / "league.py"
)


def load_module():
    spec = importlib.util.spec_from_file_location("league_discovery", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeClient:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.urls = []

    def get_json(self, url):
        self.urls.append(url)
        if self.error is not None:
            raise self.error
        return self.payload


class LeagueDiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.league = load_module()

    def test_selects_current_softcore_when_softcore_and_hardcore_are_current(self):
        client = FakeClient(
            [
                {"Value": "Runes of Aldur", "ShortName": "runes", "IsCurrent": True},
                {"Value": "HC Runes of Aldur", "ShortName": "runeshc", "IsCurrent": True},
                {"Value": "Fate of the Vaal", "ShortName": "vaal", "IsCurrent": False},
            ]
        )

        selected = self.league.resolve_current_leagues(
            client, "https://api.poe2scout.com/"
        )

        self.assertEqual(selected.scout, "runes")
        self.assertEqual(selected.poe_ninja, "Runes of Aldur")
        self.assertEqual(selected.source, "auto")
        self.assertTrue(selected.used_fallback)
        self.assertEqual(client.urls, [
            "https://poe.ninja/poe2/api/data/index-state",
            "https://api.poe2scout.com/poe2/Leagues",
        ])
        self.assertIn("poe.ninja", selected.warnings[0])

    def test_discovers_all_softcore_options_with_current_first(self):
        client = FakeClient(
            [
                {"Value": "Old League", "ShortName": "old", "IsCurrent": False},
                {"Value": "HC Current", "ShortName": "currenthc", "IsCurrent": True},
                {"Value": "Current League", "ShortName": "current", "IsCurrent": True},
                {"Value": "Old League", "ShortName": "old", "IsCurrent": False},
            ]
        )

        options = self.league.discover_league_options(
            client, "https://api.poe2scout.com"
        )

        self.assertEqual(
            [(item.scout, item.poe_ninja, item.is_current) for item in options],
            [("current", "Current League", True), ("old", "Old League", False)],
        )
        self.assertEqual(client.urls, ["https://api.poe2scout.com/poe2/Leagues"])

    def test_discovers_poe1_pc_realm_without_reusing_poe2_realm(self):
        client = FakeClient(
            [{"Value": "PC League", "ShortName": "pc-league", "IsCurrent": True}]
        )

        options = self.league.discover_realm_league_options(
            client, "https://api.poe2scout.com", "pc"
        )

        self.assertEqual(options[0].scout, "pc-league")
        self.assertEqual(client.urls, ["https://api.poe2scout.com/pc/Leagues"])

    def test_history_only_directory_does_not_label_history_as_latest(self):
        options = self.league.discover_league_options(
            FakeClient([{"Value": "Old", "ShortName": "old", "IsCurrent": False}]),
            "https://api.poe2scout.com",
        )
        self.assertFalse(options[0].is_latest)
        self.assertEqual(options[0].label, "Old")

    def test_accepts_wrapped_response_and_field_aliases(self):
        client = FakeClient(
            {
                "data": [
                    {
                        "name": "Future League",
                        "short_name": "future",
                        "is_current": "true",
                        "is_hardcore": False,
                    },
                    {
                        "name": "HC Future League",
                        "short_name": "futurehc",
                        "is_current": 1,
                        "is_hardcore": True,
                    },
                ]
            }
        )

        selected = self.league.resolve_current_leagues(client, "https://example.invalid")

        self.assertEqual((selected.scout, selected.poe_ninja), ("future", "Future League"))
        self.assertIn("poe.ninja", selected.warnings[0])

    def test_both_explicit_values_skip_discovery(self):
        client = FakeClient(error=AssertionError("must not request"))

        selected = self.league.resolve_current_leagues(
            client,
            "https://example.invalid",
            explicit_scout=" custom-scout ",
            explicit_ninja=" Custom Ninja ",
        )

        self.assertEqual((selected.scout, selected.poe_ninja), ("custom-scout", "Custom Ninja"))
        self.assertEqual(selected.source, "explicit")
        self.assertEqual(client.urls, [])

    def test_partial_explicit_value_overrides_only_its_provider(self):
        client = FakeClient(
            [{"value": "New League", "shortName": "new", "current": True}]
        )

        selected = self.league.resolve_current_leagues(
            client,
            "https://example.invalid/",
            explicit_scout="new",
        )

        self.assertEqual(selected.scout, "new")
        self.assertEqual(selected.poe_ninja, "New League")
        self.assertEqual(selected.source, "explicit+auto")

    def test_request_failure_does_not_invent_a_current_league(self):
        client = FakeClient(error=TimeoutError("deadline"))

        with self.assertRaisesRegex(ValueError, "deadline"):
            self.league.resolve_current_leagues(client, "https://example.invalid")

    def test_partial_explicit_value_survives_discovery_failure(self):
        selected = self.league.resolve_current_leagues(
            FakeClient(payload={"unexpected": []}),
            "https://example.invalid",
            explicit_ninja="Manual Ninja",
        )

        self.assertEqual(selected.scout, "")
        self.assertEqual(selected.poe_ninja, "Manual Ninja")
        self.assertEqual(selected.source, "explicit+fallback")

    def test_bad_schema_variants_do_not_revive_a_historical_default(self):
        payloads = (
            None,
            "not-json-object",
            {},
            {"data": [{"Value": "Old", "ShortName": "old", "IsCurrent": False}]},
            {"data": [{"Value": "Missing Short Name", "IsCurrent": True}]},
        )

        for payload in payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    self.league.resolve_current_leagues(FakeClient(payload=payload), "https://example.invalid")

    def test_multiple_current_leagues_keep_the_provider_order(self):
        selected = self.league.resolve_current_leagues(FakeClient(payload=[
            {"Value": "New", "ShortName": "new", "IsCurrent": True},
            {"Value": "Old", "ShortName": "old", "IsCurrent": True},
        ]), "https://example.invalid")
        self.assertEqual((selected.scout, selected.poe_ninja), ("new", "New"))

    def test_partial_manual_identity_never_borrows_another_league(self):
        selected = self.league.resolve_current_leagues(FakeClient(payload=[
            {"Value": "New", "ShortName": "new", "IsCurrent": True},
        ]), "https://example.invalid", explicit_ninja="Old")
        self.assertEqual((selected.scout, selected.poe_ninja), ("", "Old"))

    def test_ninja_directory_supplies_latest_without_calling_scout(self):
        calls = []
        class NinjaClient:
            def get_json(self, url):
                calls.append(url)
                if url.endswith('/Leagues'):
                    return [{"Value": "Old", "ShortName": "old", "IsCurrent": True}]
                return {"economyLeagues": [
                    {"name": "HC New", "hardcore": True},
                    {"name": "Standard"}, {"name": "Early Access"},
                    {"name": "Private", "isPrivate": True},
                    {"name": "New", "hardcore": False, "indexed": False},
                ]}
        selected = self.league.resolve_current_leagues(NinjaClient(), "https://example.invalid")
        self.assertEqual((selected.scout, selected.poe_ninja, selected.source), ("", "New", "ninja"))
        self.assertEqual(calls, ["https://poe.ninja/poe2/api/data/index-state"])
        self.assertEqual(selected.warnings, ())

    def test_duplicate_identical_softcore_rows_are_not_ambiguous(self):
        row = {"Value": "Runes of Aldur", "ShortName": "runes", "IsCurrent": True}
        selected = self.league.resolve_current_leagues(
            FakeClient(payload=[row, dict(row)]), "https://example.invalid"
        )

        self.assertEqual((selected.scout, selected.poe_ninja), ("runes", "Runes of Aldur"))
        self.assertEqual(selected.source, "auto")

    def test_explicit_hardcore_flag_takes_priority_over_name_heuristic(self):
        client = FakeClient(
            [
                {
                    "Value": "HC-like Softcore Name",
                    "ShortName": "softcorehc",
                    "IsCurrent": True,
                    "IsHardcore": False,
                },
                {
                    "Value": "Hardcore Other",
                    "ShortName": "other",
                    "IsCurrent": True,
                    "IsHardcore": True,
                },
            ]
        )

        selected = self.league.resolve_current_leagues(client, "https://example.invalid")

        self.assertEqual(
            (selected.scout, selected.poe_ninja),
            ("softcorehc", "HC-like Softcore Name"),
        )

    def test_dynamic_options_keep_provider_ids_paired_per_season(self):
        client = FakeClient(
            [
                {"Value": "Season One", "ShortName": "one", "IsCurrent": False},
                {"Value": "Season Two", "ShortName": "two", "IsCurrent": True},
            ]
        )

        options = self.league.discover_league_options(client, "https://example.invalid")

        self.assertEqual(
            [(item.scout, item.poe_ninja) for item in options],
            [("two", "Season Two"), ("one", "Season One")],
        )

    def test_current_options_keep_provider_order_with_transition_duplicates(self):
        client = FakeClient(
            [
                {"Value": "Forbidden Rites", "ShortName": "forbiddenrites", "IsCurrent": True},
                {"Value": "HC Forbidden Rites", "ShortName": "forbiddenriteshc", "IsCurrent": True},
                {"Value": "Runes of Aldur", "ShortName": "runes", "IsCurrent": True},
                {"Value": "HC Runes of Aldur", "ShortName": "runeshc", "IsCurrent": True},
            ]
        )

        options = self.league.discover_league_options(
            client, "https://example.invalid"
        )

        self.assertEqual(
            [(item.scout, item.poe_ninja) for item in options],
            [
                ("forbiddenrites", "Forbidden Rites"),
                ("runes", "Runes of Aldur"),
            ],
        )
        self.assertEqual(
            [item.label for item in options],
            ["Forbidden Rites（最新）", "Runes of Aldur"],
        )


if __name__ == "__main__":
    unittest.main()
