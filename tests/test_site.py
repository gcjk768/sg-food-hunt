from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

from sgfoodhunt.config import AppConfig, Secrets
from sgfoodhunt.enrich.geocode import onemap_state, onemap_token
from sgfoodhunt.http.cache import read_json, write_json
from sgfoodhunt.site import GROUPS, _cuisines, build_site
from sgfoodhunt.storage.runs import RunStore
from tests.test_stage5 import _scores, _venue, _write_run


def test_build_site_groups_ranked_venues(app_config: AppConfig, run_store: RunStore) -> None:
    venues = [
        # first seen in this run and first written up 19 days before it -> new
        {**_venue("v1", "Alpha", first_seen="20260908T000000Z"), "earliest_evidence": "2026-08-20"},
        _venue("v2", "Beta", rating=3.5),
        _venue("v3", "Gamma"),  # not ranked anywhere -> left out
    ]
    scores = _scores([("v1", "Alpha"), ("v2", "Beta")])
    scores["hawker_family"] = [
        {
            "venue_id": "v2",
            "name": "Beta",
            "score": 0.5,
            "rank": 1,
            "components": {"food": 0.3},
            "adjustments": {},
            "excluded_reason": None,
            "hidden": False,
        },
        {
            "venue_id": "v3",
            "name": "Gamma",
            "score": 0.1,
            "rank": None,
            "components": {},
            "adjustments": {},
            "excluded_reason": "closed",
            "hidden": False,
        },
    ]
    _write_run(
        run_store, "20260901T000000Z", venues[1:], _scores([("v2", "Beta")])
    )  # bootstrap run
    _write_run(run_store, "20260908T000000Z", venues, scores)
    write_json(
        run_store.run_dir("20260908T000000Z") / "diff.json",
        {
            "prev_run_id": "20260901T000000Z",
            "categories": [
                {
                    "key": "cafes_date",
                    "display_name": "x",
                    "entered": [{"venue_id": "v1", "name": "Alpha", "rank": 1}],
                    "left": [],
                }
            ],
            "new_venues": [{"venue_id": "v1"}],
        },
    )
    data_dir = app_config.resolve(app_config.settings.paths.data_dir)
    write_json(
        data_dir / "promos.json",
        {
            "found_at": "2026-09-08T00:00:00+00:00",
            "promos": {
                "Alpha": {
                    "deal": "1-for-1 brunch",
                    "ends": None,
                    "url": "https://x.test/deal",
                    "festive": False,
                }
            },
        },
    )

    path = build_site(app_config, run_store)
    data = read_json(path)
    assert path == data_dir / "site" / "data.json"
    assert set(data["venues"]) == {"v1", "v2"}
    assert [g["key"] for g in data["groups"]] == ["cafes", "hawker"]
    assert data["groups"][0]["categories"] == ["cafes_date"]
    assert [r["id"] for r in data["categories"]["cafes_date"]["ranked"]] == ["v1", "v2"]
    assert [r["id"] for r in data["categories"]["hawker_family"]["ranked"]] == [
        "v2"
    ]  # excluded dropped
    alpha, beta = data["venues"]["v1"], data["venues"]["v2"]
    assert (
        alpha["new"] is True
        and beta["new"] is False
        and alpha["worth"] is True
        and alpha["promo"]["deal"] == "1-for-1 brunch"
    )
    assert beta["worth"] is False and "3.5" in beta["why"] and beta["promo"] is None
    assert alpha["per_pax"] == 35.0 and alpha["halal"] is True and alpha["mrt"] == "Orchard"
    assert alpha["sources"][0]["url"] == "https://sethlui.test/x"
    assert data["changes"]["entered"] == [
        {"category": "cafes_date", "label": "x", "id": "v1", "rank": 1}
    ]
    assert data["changes"]["new_venues"] == ["v1"] and data["promos"]["count"] == 1
    # a list the previous run did not have (just switched on) does not flood "since the last run"
    diff_path = run_store.run_dir("20260908T000000Z") / "diff.json"
    diff = read_json(diff_path)
    diff["categories"].append(
        {
            "key": "hawker_family",
            "display_name": "h",
            "entered": [{"venue_id": "v2", "name": "Beta", "rank": 1}],
            "left": [],
        }
    )
    write_json(diff_path, diff)
    entered = read_json(build_site(app_config, run_store))["changes"]["entered"]
    assert [e["category"] for e in entered] == ["cafes_date"]


def _jwt(exp: float) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJSUzI1NiJ9.{body}.sig"


def test_onemap_token_choice(tmp_path: Path) -> None:
    now = time.time()
    assert onemap_token(Secrets(), tmp_path) is None
    live, dead = _jwt(now + 3600), _jwt(now - 3600)
    assert onemap_token(Secrets(onemap_access_token=live), tmp_path, now) == live
    assert onemap_token(Secrets(onemap_access_token=dead), tmp_path, now) is None
    assert "EXPIRED" in onemap_state(Secrets(onemap_access_token=dead), now)
    assert "valid until" in onemap_state(Secrets(onemap_access_token=live), now)
    assert onemap_state(Secrets(), now).startswith("onemap: no account")
    # a saved login token is reused without a network call
    write_json(tmp_path / "onemap_token.json", {"token": "saved", "renew_at": now + 100})
    assert (
        onemap_token(Secrets(onemap_email="a@b.c", onemap_password="p"), tmp_path, now) == "saved"
    )


def test_site_reads_ranked_venues_missing_from_the_run(
    app_config: AppConfig, run_store: RunStore
) -> None:
    """A price tier ranks registry venues this run did not see; the page shows them, no rank gaps."""
    seen, old = _venue("v1", "Alpha"), _venue("v9", "Old Place")
    _write_run(
        run_store, "20260908T000000Z", [seen], _scores([("v9", "Old Place"), ("v1", "Alpha")])
    )
    write_json(
        app_config.resolve(app_config.settings.paths.data_dir) / "venues.json",
        {"next_id": 10, "venues": [seen, old]},
    )
    data = read_json(build_site(app_config, run_store))
    assert [r["id"] for r in data["categories"]["cafes_date"]["ranked"]] == ["v9", "v1"]
    assert data["venues"]["v9"]["name"] == "Old Place"


def test_michelin_tabs_per_star_level(app_config: AppConfig, run_store: RunStore) -> None:
    v3, v2, vs = _venue("a", "Odette"), _venue("b", "Jaan"), _venue("c", "Candlenut")
    v3["michelin"], v2["michelin"], vs["michelin"] = "3 Stars", "2 Stars", "Star"
    scores: dict[str, list[dict[str, object]]] = {
        "michelin_stars": [
            {
                "venue_id": vid,
                "name": n,
                "score": 1 - i / 10,
                "rank": i + 1,
                "components": {},
                "adjustments": {},
                "excluded_reason": None,
                "hidden": False,
            }
            for i, (vid, n) in enumerate([("b", "Jaan"), ("a", "Odette"), ("c", "Candlenut")])
        ]
    }
    _write_run(run_store, "20260908T000000Z", [v3, v2, vs], scores)
    data = read_json(build_site(app_config, run_store))
    assert "michelin_stars" not in data["categories"]
    assert [r["id"] for r in data["categories"]["michelin_3"]["ranked"]] == ["a"]
    assert data["categories"]["michelin_2"]["ranked"][0] == {
        **data["categories"]["michelin_2"]["ranked"][0],
        "id": "b",
        "rank": 1,
    }
    assert data["categories"]["michelin_star"]["label"].startswith("Michelin-starred")
    assert "michelin_1" not in data["categories"]  # no 1-star venue: no empty tab
    assert [g["categories"] for g in data["groups"] if g["key"] == "michelin"] == [
        ["michelin_3", "michelin_2", "michelin_star"]
    ]


def test_curated_dishes_and_izakaya_list(app_config: AppConfig, run_store: RunStore) -> None:
    """curated.json fills dishes by name and adds a hand-picked Izakaya list (ids pick known venues)."""
    v1 = _venue("v1", "Alpha")
    _write_run(run_store, "20260908T000000Z", [v1], _scores([("v1", "Alpha")]))
    curated = {
        "dishes": {"Alpha": ["Dish A", "Dish B", "Dish C"]},
        "izakaya": [
            {"id": "v1"},
            {
                "name": "Bar X",
                "lat": 1.2796,
                "lng": 103.8428,
                "dishes": ["Yakitori"],
                "source": {"url": "https://x.test"},
            },
        ],
    }
    write_json(app_config.config_dir / "curated.json", curated)
    data = read_json(build_site(app_config, run_store))
    assert data["venues"]["v1"]["dishes"] == ["Dish A", "Dish B", "Dish C"]
    assert [r["id"] for r in data["categories"]["izakaya"]["ranked"]] == ["v1", "x002"]
    assert data["venues"]["x002"]["mrt"] and data["venues"]["x002"]["worth"]
    assert any(g["key"] == "izakaya" for g in data["groups"])


def test_curated_hide_keeps_closed_venues_off_every_list(
    app_config: AppConfig, run_store: RunStore
) -> None:
    v1, v2 = _venue("v1", "Alpha"), _venue("v2", "Gone Cafe")
    _write_run(
        run_store, "20260908T000000Z", [v1, v2], _scores([("v1", "Alpha"), ("v2", "Gone Cafe")])
    )
    write_json(app_config.config_dir / "curated.json", {"hide": ["Gone Cafe"]})
    data = read_json(build_site(app_config, run_store))
    assert "v1" in data["venues"] and "v2" not in data["venues"]
    assert all(r["id"] != "v2" for c in data["categories"].values() for r in c["ranked"])


def test_weekly_check_closed_venues_are_hidden(app_config: AppConfig, run_store: RunStore) -> None:
    v1, v2 = _venue("v1", "Alpha"), _venue("v2", "Gone Cafe")
    _write_run(
        run_store, "20260908T000000Z", [v1, v2], _scores([("v1", "Alpha"), ("v2", "Gone Cafe")])
    )
    data_dir = app_config.resolve(app_config.settings.paths.data_dir)
    write_json(
        data_dir / "closed.json", {"closed": {"Gone Cafe": {"note": "x", "url": "https://x"}}}
    )
    data = read_json(build_site(app_config, run_store))
    assert "v1" in data["venues"] and "v2" not in data["venues"]


def test_ice_cream_list_is_its_own_group(app_config: AppConfig, run_store: RunStore) -> None:
    v1 = _venue("v1", "Alpha")
    _write_run(run_store, "20260908T000000Z", [v1], _scores([("v1", "Alpha")]))
    shop = {"name": "Cone Shop", "lat": 1.2796, "lng": 103.8428, "dishes": ["Salted Caramel"]}
    write_json(app_config.config_dir / "curated.json", {"ice_cream": [{"id": "v1"}, shop]})
    data = read_json(build_site(app_config, run_store))
    assert [r["id"] for r in data["categories"]["ice_cream"]["ranked"]] == ["v1", "y002"]
    assert data["venues"]["y002"]["why"] == "well-liked ice cream pick"
    assert any(g["key"] == "ice_cream" and g["icon"] == "ice-cream" for g in data["groups"])


def test_scraped_ice_cream_finds_join_the_hand_picked_list(
    app_config: AppConfig, run_store: RunStore
) -> None:
    v1, v2 = _venue("v1", "Cone Place"), _venue("v2", "Plain Cafe")
    v1["cuisine"], v2["cuisine"] = ["Ice cream"], ["Cafe"]
    _write_run(
        run_store, "20260908T000000Z", [v1, v2],
        {"icecream_hunt": _scores([("v1", "Cone Place"), ("v2", "Plain Cafe")])["cafes_date"]},
    )  # fmt: skip
    write_json(app_config.config_dir / "curated.json", {"ice_cream": []})
    data = read_json(build_site(app_config, run_store))
    assert [r["id"] for r in data["categories"]["ice_cream"]["ranked"]] == ["v1"]
    assert "icecream_hunt" not in data["categories"]


def test_cuisines_come_from_the_places_own_words() -> None:
    row = {"name": "Kin Sushi", "cuisine": [], "summary": "great char kway teow and gelato",
           "dishes": [], "tags": []}  # fmt: skip
    assert _cuisines(row) == ["Japanese", "Local & hawker", "Desserts"]
    # "carrot cake" is a hawker dish, not a dessert
    assert _cuisines({**row, "name": "Carrot Cake Stall", "summary": None}) == ["Local & hawker"]


def test_site_rows_carry_cuisines(app_config: AppConfig, run_store: RunStore) -> None:
    v1 = _venue("v1", "Alpha Ramen")
    _write_run(run_store, "20260908T000000Z", [v1], _scores([("v1", "Alpha Ramen")]))
    data = read_json(build_site(app_config, run_store))
    assert data["venues"]["v1"]["cuisines"] == ["Japanese"]
    assert data["cuisines"][0] == "Japanese"


def test_site_row_marks_an_estimated_price(app_config: AppConfig) -> None:
    from sgfoodhunt.site import _venue_row

    guessed = _venue_row(
        app_config,
        {**_venue("v1", "A"), "price_level": None, "price_estimate": 2},
        [(1, "x")],
        False,
        None,
    )
    assert guessed["price_level"] == 2 and guessed["price_est"] is True and guessed["per_pax"] == 35
    stated = _venue_row(
        app_config,
        {**_venue("v1", "A"), "price_level": 1, "price_estimate": 2},
        [(1, "x")],
        False,
        None,
    )
    assert stated["price_level"] == 1 and stated["price_est"] is False
    unknown = _venue_row(
        app_config,
        {**_venue("v1", "A"), "price_level": None, "price_estimate": 0},
        [(1, "x")],
        False,
        None,
    )
    assert unknown["price_level"] is None and unknown["price_est"] is False


def test_dates_and_occasion_lists_have_a_place_on_the_site(app_config: AppConfig) -> None:
    """Every date and occasion list in categories.yaml sits in a website group, the new ones first."""
    groups = {key: cats for key, _label, _icon, cats in GROUPS}
    assert groups["date"][0] == "dates"
    assert {"occasion_valentines", "occasion_anniversary", "occasion_birthday"} <= set(
        groups["occasion"]
    )
    for key in ("dates", "occasion_valentines", "occasion_anniversary", "occasion_birthday"):
        cat = app_config.categories.get(key)
        assert cat.digest_only and cat.party_size == 2  # website only, a table for two
    assert {"restaurants_date", "rooftop_waterfront_date"} <= set(
        app_config.categories.get("dates").pool_from
    )


def test_new_badge_needs_a_dated_article_from_the_last_60_days(
    app_config: AppConfig, run_store: RunStore
) -> None:
    """First seen by the tool is not "new": a config change once first-saw 389 old places in a day
    and badged them all (2026-12-27)."""
    run = "20260908T000000Z"
    venues = [
        {**_venue("v1", "Fresh", first_seen=run), "earliest_evidence": "2026-07-15"},  # 55 days
        {**_venue("v2", "Old Favourite", first_seen=run), "earliest_evidence": "2021-12-01"},
        _venue("v3", "Undated", first_seen=run),
        # in a new_ list: the ranking already checked its date
        {**_venue("v4", "Listed"), "earliest_evidence": "2026-08-30"},
    ]
    scores = _scores([(v["id"], v["name"]) for v in venues[:3]])
    scores["new_cafes"] = [{**scores["cafes_date"][0], "venue_id": "v4", "name": "Listed"}]
    _write_run(run_store, "20260901T000000Z", [_venue("v9", "Seed")], _scores([("v9", "Seed")]))
    _write_run(run_store, run, venues, scores)
    rows = read_json(build_site(app_config, run_store))["venues"]
    assert {k: v["new"] for k, v in rows.items()} == {
        "v1": True,
        "v2": False,
        "v3": False,
        "v4": True,
    }


def test_saved_promos_are_not_shown_once_stale(app_config: AppConfig, run_store: RunStore) -> None:
    """A search with no answer keeps the last promos.json (promos.py), so the page must not show a
    deal past its end date, nor anything from a file older than three weeks."""
    run = "20260908T000000Z"
    venues = [_venue("v1", "Alpha"), _venue("v2", "Beta")]
    _write_run(run_store, run, venues, _scores([("v1", "Alpha"), ("v2", "Beta")]))
    data_dir = app_config.resolve(app_config.settings.paths.data_dir)
    deal = {"deal": "1-for-1", "url": "https://x.test/d", "festive": False}
    promos = {"Alpha": {**deal, "ends": "2026-09-07"}, "Beta": {**deal, "ends": None}}
    write_json(
        data_dir / "promos.json", {"found_at": "2026-09-01T00:00:00+00:00", "promos": promos}
    )
    data = read_json(build_site(app_config, run_store))
    assert data["venues"]["v1"]["promo"] is None  # ended the day before the run
    assert data["venues"]["v2"]["promo"]["deal"] == "1-for-1" and data["promos"]["count"] == 1
    write_json(
        data_dir / "promos.json", {"found_at": "2026-08-10T00:00:00+00:00", "promos": promos}
    )
    data = read_json(build_site(app_config, run_store))
    assert data["venues"]["v2"]["promo"] is None and data["promos"]["count"] == 0


def test_the_heading_a_place_was_found_under_still_tells_its_cuisine() -> None:
    from sgfoodhunt.site import _cuisines

    row: dict[str, Any] = {
        "name": "Cake Spade",
        "cuisine": [],
        "summary": None,
        "dishes": [],
        "tags": [],
    }
    assert _cuisines(row) == []
    assert _cuisines(row, ["Cake Spade – Pastel pink cake shop"]) == ["Desserts"]
