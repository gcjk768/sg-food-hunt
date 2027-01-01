from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from sgfoodhunt.config import AppConfig
from sgfoodhunt.dedup import Evidence, Venue, VenueRegistry, build_venues
from sgfoodhunt.scoring import PersonalNote, score_category
from sgfoodhunt.scoring.score import bayesian_rating, recency_weight

RUN = "20260901T000000Z"


def row(source: str, name: str, category: str = "zichar_family", **kw: Any) -> dict[str, Any]:
    base = {
        "run_id": RUN,
        "source_key": source,
        "category_key": category,
        "category_group": "family",
        "party_size": 5,
        "query": "best zi char Singapore",
        "page_url": f"https://{source}.test/{name.replace(' ', '-')}",
        "source_ref": None,
        "name": name,
        "name_zh": None,
        "brand": None,
        "address": None,
        "postal_code": None,
        "lat": None,
        "lng": None,
        "phone": None,
        "website": None,
        "booking_url": None,
        "rating": None,
        "review_count": None,
        "price_level": None,
        "price_text": None,
        "cuisine": [],
        "opening_hours": None,
        "business_status": None,
        "michelin": None,
        "hygiene_grade": None,
        "snippet": None,
        "confidence": 1.0,
        "extra": {},
        "captured_at": "2026-09-01T00:00:00+00:00",
    }
    base.update(kw)
    return base


def test_registry_matching_paths(tmp_path: Path) -> None:
    reg = VenueRegistry(tmp_path / "venues.json")
    rows = [
        row(
            "google_places",
            "Keng Eng Kee Seafood",
            source_ref="ChIJ_kek",
            postal_code="150124",
            phone="+65 6272 1038",
            address="124 Bukit Merah Lane 1, Singapore 150124",
            rating=4.3,
            review_count=2100,
            price_level=1,
            cuisine=["chinese_restaurant", "seafood_restaurant"],
            opening_hours={
                "weekday_descriptions": [
                    "Monday: 11:30 AM – 2:30 PM, 5:00 – 10:30 PM",
                    "Saturday: 11:30 AM – 10:30 PM",
                    "Sunday: 11:30 AM – 10:30 PM",
                ]
            },
            extra={
                "good_for_groups": True,
                "good_for_children": True,
                "reservable": True,
                "reviews": [
                    {
                        "rating": 5,
                        "published_at": "2026-05-01T10:00:00Z",
                        "snippet": "Great family zi char, saw it on tiktok",
                        "social_words": 1,
                    }
                ],
            },
        ),
        row(
            "sethlui",
            "Keng Eng Kee Seafood (琼荣记)",
            postal_code="150124",
            name_zh="琼荣记",
            snippet="romantic? no, but family favourite",
            extra={"article_title": "Best zi char", "published_at": "2026-03-14"},
        ),
        row("burpple", "KEK Seafood", phone="+65 6272 1038"),  # phone relink
        row(
            "michelin",
            "Keng Eng Kee Seafood",
            michelin="Bib Gourmand",
            website="https://guide.michelin.com/x",
        ),
        row(
            "reddit", "Keng Eng Kee", confidence=0.6, snippet="**Keng Eng Kee** is the one"
        ),  # fuzzy, low conf attaches
        row("reddit", "Some Unknown Stall", confidence=0.4),  # low conf, never creates
        row(
            "sfa",
            "KENG ENG KEE SEAFOOD",
            postal_code="150124",
            hygiene_grade="A",
            confidence=0.0,
            extra={"enrich_only": True},
        ),
        row(
            "sfa",
            "Random Licensee",
            postal_code="999999",
            hygiene_grade="C",
            confidence=0.0,
            extra={"enrich_only": True},
        ),
        row(
            "google_places",
            "Keng Eng Kee Seafood",
            source_ref="ChIJ_kek",
            category="family_weekend",
            query="family restaurants",
            rating=4.3,
            review_count=2100,
        ),
        row(
            "chope",
            "Two Chefs Eating Place",
            postal_code="140116",
            booking_url="https://chope.test/two-chefs",
        ),
    ]
    stats = reg.ingest(rows, RUN, independent_sources={"sethlui", "burpple", "michelin", "reddit"})
    assert stats.created == 2 and stats.skipped_low_confidence == 2
    assert (
        stats.by_method["place_id"] == 1
        and stats.by_method["phone"] == 1
        and stats.by_method["name_postal"] >= 1
    )
    kek = next(v for v in reg.venues.values() if v.name == "Keng Eng Kee Seafood")
    assert kek.id == "v00001"
    assert (
        kek.postal_code == "150124"
        and kek.region == "Central"
        and (kek.district or "").startswith("D03")
    )
    assert kek.name_zh == "琼荣记" and "KEK Seafood" in kek.aliases
    assert kek.cuisine == ["Chinese", "Seafood"] and kek.price_level == 1
    assert kek.hours is not None
    assert (
        kek.hours["mon"] == [["11:30", "14:30"], ["17:00", "22:30"]] and kek.open_weekends is True
    )
    assert kek.michelin == "Bib Gourmand" and kek.hygiene_grade == "A"
    assert kek.flags["good_for_groups"] is True and kek.flags["kid_friendly"] is True
    assert kek.ratings["google_places"] == {"rating": 4.3, "review_count": 2100}
    assert kek.social_words == 1 and len(kek.review_snippets) == 1
    assert sorted(kek.independent_sources) == ["burpple", "michelin", "reddit", "sethlui"]
    assert kek.category_keys == ["family_weekend", "zichar_family"]
    assert kek.earliest_evidence == "2026-03-14"
    methods = {m.method for m in stats.merges}
    assert "phone" in methods and "fuzzy_name" in methods
    assert all(m.kept_venue_id == kek.id for m in stats.merges)
    # persistence keeps ids stable
    reg.save()
    reg2 = VenueRegistry(tmp_path / "venues.json")
    assert reg2.venues["v00001"].name == "Keng Eng Kee Seafood" and reg2.venues["v00001"].evidence
    stats2 = reg2.ingest(
        [row("eatbook", "Keng Eng Kee Seafood", postal_code="150124")],
        "20260908T000000Z",
        {"eatbook"},
    )
    assert stats2.created == 0 and reg2.venues["v00001"].last_seen_run == "20260908T000000Z"
    assert reg2.venues["v00001"].first_seen_run == RUN


def test_fuzzy_requires_compatible_postal(tmp_path: Path) -> None:
    reg = VenueRegistry(tmp_path / "venues.json")
    reg.ingest([row("sethlui", "Ah Hua Zi Char", postal_code="310123")], RUN, {"sethlui"})
    reg.ingest(
        [row("eatbook", "Ah Hua Zichar", postal_code="460999")], RUN, {"eatbook"}
    )  # different outlet
    assert len(reg.venues) == 2
    stats = reg.ingest(
        [row("burpple", "Ah Hua Zichar")], RUN, {"burpple"}
    )  # no postal: fuzzy attach allowed
    assert stats.attached == 1


def test_fuzzy_match_does_not_swallow_names_that_share_words(tmp_path: Path) -> None:
    path = tmp_path / "venues.json"
    reg = VenueRegistry(path)
    names = [
        "Rice",
        "Market Bistro",
        "Ah Tai Hainanese Chicken Rice",
        "Jaan",
        "Hong Kong Soya Sauce Chicken Rice & Noodle",  # every word of "Rice" is in here
        "Ghim Moh Road Market & Food Centre",
        "Tian Tian Hainanese Chicken Rice",  # shares only the dish with Ah Tai
    ]
    for name in names:
        reg.ingest([row("sethlui", name)], RUN, {"sethlui"})
    assert sorted(v.name for v in reg.venues.values()) == sorted(names)
    stats = reg.ingest([row("eatbook", "Jaan by Kirk Westaway")], RUN, {"eatbook"})
    assert stats.created == 0  # the short name leads the long one: same place
    stats = reg.ingest([row("sethlui", "New menu: Jaan")], RUN, {"sethlui"})
    assert stats.created == 0  # news wording in front of the name is not another place
    reg.ingest([row("sethlui", "Curry Fish Head")], RUN, {"sethlui"})
    stats = reg.ingest([row("eatbook", "Curry Cafe")], RUN, {"eatbook"})
    assert (
        stats.created == 1
    )  # "curry" is one word left of "Curry Cafe": too little to lead a match

    # a registry saved by the old rule: the swallowed name is an alias and would match exactly
    rice = next(v for v in reg.venues.values() if v.name == "Rice")
    rice.aliases.append("Loy Kee Best Chicken Rice")
    reg.save()
    reg = VenueRegistry(path)
    assert reg.venues[rice.id].aliases == []
    assert reg.ingest([row("sethlui", "Loy Kee Best Chicken Rice")], RUN, {"sethlui"}).created == 1
    jaan = next(v for v in reg.venues.values() if v.name == "Jaan")
    assert jaan.aliases == ["Jaan by Kirk Westaway", "New menu: Jaan"]  # both survive the reload


def test_build_venues_writes_files(app_config: AppConfig, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    rows = [
        row("sethlui", "Cafe A", postal_code="160056"),
        row("burpple", "Cafe A", phone="+65 6220 3430", postal_code="160056"),
        row("eatbook", "Kafe A", phone="+65 6220 3430"),
    ]
    registry, stats = build_venues(app_config, rows, RUN, run_dir)
    assert len(registry.venues) == 1 and stats.created == 1
    assert (app_config.resolve(app_config.settings.paths.data_dir) / "venues.json").exists()
    seen = json.loads((run_dir / "venues.json").read_text())
    assert len(seen) == 1 and seen[0]["name"] == "Cafe A"
    merges = (run_dir / "merges.jsonl").read_text().splitlines()
    assert len(merges) == 1 and json.loads(merges[0])["method"] == "phone"


# --- scoring ---------------------------------------------------------------------------------
def test_bayesian_rating_prefers_volume() -> None:
    small = bayesian_rating(4.9, 12, prior_rating=4.2, prior_count=100)
    big = bayesian_rating(4.6, 2000, prior_rating=4.2, prior_count=100)
    assert small is not None and big is not None and big > small
    assert bayesian_rating(None, 5, 4.2, 100) is None


def test_recency_weight() -> None:
    today = date(2026, 9, 1)
    assert recency_weight("2026-09-01", today, 18, 4) == 1.0
    assert abs(recency_weight("2025-03-01", today, 18, 4) - 0.5) < 0.02
    assert recency_weight("2020-01-01", today, 18, 4) == 0.05
    assert recency_weight(None, today, 18, 4) == 0.5


def _venue(vid: str, name: str, **kw) -> Venue:
    v = Venue(id=vid, name=name)
    for k, val in kw.items():
        setattr(v, k, val)
    return v


def test_score_category_ranking_filters_and_personal(app_config: AppConfig) -> None:
    cat = app_config.categories.get("zichar_family")
    s = app_config.settings.scoring
    today = date(2026, 9, 1)
    strong = _venue(
        "v1",
        "Strong",
        ratings={"google_places": {"rating": 4.6, "review_count": 2000}},
        open_weekends=True,
        michelin="Bib Gourmand",
        flags={"good_for_groups": True},
        evidence=[
            Evidence(
                "sethlui", "u1", published_at="2026-06-01", snippet="best zi char cereal prawn"
            ),
            Evidence("eatbook", "u2", published_at="2026-05-01"),
            Evidence("michelin", "u3", published_at="2026-01-01"),
        ],
    )
    tiny = _venue(
        "v2",
        "Tiny",
        ratings={"google_places": {"rating": 4.9, "review_count": 12}},
        open_weekends=True,
        evidence=[Evidence("burpple", "u4", published_at="2026-08-01", snippet="zi char")],
    )
    closed = _venue(
        "v3",
        "Closed",
        business_status="CLOSED_PERMANENTLY",
        ratings={"google_places": {"rating": 5.0, "review_count": 500}},
    )
    weekday = _venue(
        "v4",
        "Weekday Only",
        open_weekends=False,
        ratings={"google_places": {"rating": 4.8, "review_count": 900}},
    )
    dirty = _venue(
        "v5",
        "Dirty",
        ratings={"google_places": {"rating": 4.6, "review_count": 2000}},
        hygiene_grade="C",
        open_weekends=True,
        evidence=[Evidence("sethlui", "u5", published_at="2026-06-01")],
    )
    excluded = _venue(
        "v6", "Excluded", ratings={"google_places": {"rating": 4.9, "review_count": 5000}}
    )
    visited = _venue(
        "v7",
        "Visited",
        ratings={"google_places": {"rating": 4.7, "review_count": 3000}},
        open_weekends=True,
        evidence=[Evidence("sethlui", "u7", published_at="2026-08-01")],
    )
    personal = {
        "v6": PersonalNote(status="excluded"),
        "v7": PersonalNote(status="visited", my_rating=5.0),
    }
    result = score_category(
        cat,
        [strong, tiny, closed, weekday, dirty, excluded, visited],
        s,
        personal=personal,
        trends={"v2": "declining"},
        hide_visited=True,
        today=today,
    )
    by_id = {r.venue_id: r for r in result}
    assert by_id["v3"].excluded_reason == "closed permanently"
    assert by_id["v4"].excluded_reason == "not open on weekends"
    assert by_id["v6"].excluded_reason == "excluded by you"
    assert by_id["v1"].rank == 1 and by_id["v1"].adjustments["michelin"] == s.michelin_bonus
    assert by_id["v1"].adjustments["multi_source"] == s.multi_source_bonus
    assert by_id["v1"].score > by_id["v2"].score  # 4.6 x 2000 beats 4.9 x 12
    assert by_id["v2"].adjustments["declining_trend"] == -s.declining_trend_penalty
    assert (
        by_id["v5"].adjustments["poor_hygiene"] == -s.poor_hygiene_penalty
        and by_id["v5"].score < by_id["v1"].score
    )
    assert (
        by_id["v7"].hidden
        and by_id["v7"].rank == 0
        and by_id["v7"].adjustments["personal"] == s.personal_rating_weight
    )
    ranked = [r for r in result if not r.excluded_reason and not r.hidden]
    assert [r.rank for r in ranked] == list(range(1, len(ranked) + 1))
    assert result[-1].excluded_reason  # excluded venues come last
    assert (
        abs(
            sum(by_id["v1"].components.values())
            - (by_id["v1"].score - sum(by_id["v1"].adjustments.values()))
        )
        < 1e-9
    )


def test_newly_opened_filter(app_config: AppConfig) -> None:
    cat = app_config.categories.get("new_zichar")
    s = app_config.settings.scoring
    today = date(2026, 9, 1)
    new = _venue(
        "n1",
        "Brand New",
        earliest_evidence="2026-08-20",
        evidence=[Evidence("sethlui", "u", published_at="2026-08-20")],
    )
    old = _venue(
        "n2",
        "Old Timer",
        earliest_evidence="2024-01-01",
        evidence=[Evidence("sethlui", "u", published_at="2024-01-01")],
    )
    undated = _venue("n3", "Undated")
    result = {r.venue_id: r for r in score_category(cat, [new, old, undated], s, today=today)}
    assert result["n1"].rank == 1 and result["n1"].excluded_reason is None
    assert "older than 30 days" in (result["n2"].excluded_reason or "")
    assert result["n3"].excluded_reason == "no dated evidence for opening"


def test_four_pax_bill_range_filter(app_config: AppConfig) -> None:
    from sgfoodhunt.scoring.score import hard_filter_reason

    cat = app_config.categories.get("restaurants_4pax")
    s, today = app_config.settings.scoring, date(2026, 10, 4)
    assert cat.party_size == 4 and cat.hard_filters.bill_range_sgd == (100.0, 200.0)
    reasons: dict[int | None, Any] = {}
    for level in (1, 2, 3, 4, None):
        v = Venue(id=f"v{level}", name="V")
        v.price_level = level
        reasons[level] = hard_filter_reason(v, cat, s, today)
    assert reasons[2] is None and reasons[None] is None  # S$140 for 4 fits; unknown price is kept
    assert "S$60" in reasons[1] and "S$320" in reasons[3] and "S$640" in reasons[4]


def test_price_tier_filter(app_config: AppConfig) -> None:
    from sgfoodhunt.scoring.score import hard_filter_reason

    s, today = app_config.settings.scoring, date(2026, 10, 17)
    tiers = {
        k: app_config.categories.get(k)
        for k in ("restaurants_cheap", "restaurants_affordable", "restaurants_expensive")
    }
    assert all(c.digest_only and "restaurants_date" in c.pool_from for c in tiers.values())

    def ok(level: int | None, key: str, found_by: str = "restaurants_date") -> bool:
        v = Venue(id="v", name="V", price_level=level)
        v.evidence = [
            Evidence(source_key="eatbook", url="https://x.test", category_keys=[found_by])
        ]
        return hard_filter_reason(v, tiers[key], s, today) is None

    assert ok(1, "restaurants_cheap") and not ok(2, "restaurants_cheap")
    assert ok(2, "restaurants_affordable") and not ok(1, "restaurants_affordable")
    assert (
        ok(3, "restaurants_expensive")
        and ok(4, "restaurants_expensive")
        and not ok(2, "restaurants_expensive")
    )
    # no price: only when the tier's own search found it
    assert not ok(None, "restaurants_cheap") and ok(
        None, "restaurants_cheap", found_by="restaurants_cheap"
    )


def test_michelin_detector_is_strict() -> None:
    from sgfoodhunt.dedup.registry import michelin_from_text as m

    # real snippets from the NAS registry, 2026-10-17
    assert (
        m("the world's first Michelin-starred Peranakan restaurant calls our Little Red Dot home")
        == "Star"
    )
    assert m("it's the only two-Michelin-starred sushi spot in Singapore") == "2 Stars"
    assert (
        m("This two Michelin-starred restaurant knows a thing or two about fine dining")
        == "2 Stars"
    )
    assert m("Psst: with its one Michelin star, t") == "1 Star"
    assert m("Chuan Kee Boneless Braised Duck, a Bib Gourmand stall") == "Bib Gourmand"
    # someone else's award
    assert (
        m("Cafe Natsu is the brainchild of Lewis Barker, head chef of Michelin-starred Sommer.")
        is None
    )
    assert (
        m("Fans of one Michelin-starred Whitegrass and master tea artisan Hvala can look forward")
        is None
    )
    assert (
        m("the great mind that brought us the one-Michelin-starred restaurant, Waku Ghin") is None
    )
    assert m("a different personality with the same amazing Michelin-starred food") is None
    assert (
        m("chef-owner Louisa Lim, who led three Michelin-starred restaurant Odette's pastry")
        is None
    )
    # round 2, real snippets
    assert (
        m("Conceptualised by chef Mauro Colagreco of the three Michelin-starred Mirazur in France")
        is None
    )
    assert (
        m("Founded by Michelin-starred chef Tetsuya Wakuda, this celebrity chef restaurant") is None
    )
    assert (
        m("an underwater dining experience with a menu created by a Michelin-starred chef. That")
        is None
    )
    assert m("What do you get when a three Michelin-starred vision meets Hyundai") is None
    assert (
        m(
            "the founder of Wagamama chain and Michelin-starred award-winning Hakkasan, launched Madame Fan"
        )
        is None
    )
    assert (
        m(
            "The only Asian outpost of Chef Nancy Silverton's one Michelin starred Osteria Mozza in Los Angeles"
        )
        is None
    )
    assert m("head to Cherry Garden by Chef Fei, where Michelin-starred") is None
    assert m("Les Amis delivers a three Michelin-starred fine dining experience") == "3 Stars"
    assert m("Take Michelin-starred Restaurant Jag, for instance.") == "Star"
    # a later sentence about this venue still counts
    assert (
        m("Head chef of Michelin-starred Sommer opens here. Psst: it holds one Michelin star")
        == "1 Star"
    )


def test_michelin_lists(app_config: AppConfig) -> None:
    from sgfoodhunt.scoring.score import hard_filter_reason

    s, today = app_config.settings.scoring, date(2026, 10, 17)
    stars, bib = (
        app_config.categories.get("michelin_stars"),
        app_config.categories.get("michelin_bib"),
    )
    assert stars.digest_only and bib.digest_only and "hawker_family" in bib.pool_from

    def venue(award: str | None) -> Venue:
        return Venue(id=award or "none", name="V", michelin=award)

    assert hard_filter_reason(venue("2 Stars"), stars, s, today) is None
    assert hard_filter_reason(venue("Star"), stars, s, today) is None
    assert hard_filter_reason(venue("Bib Gourmand"), stars, s, today) == "no Michelin star"
    assert hard_filter_reason(venue("Bib Gourmand"), bib, s, today) is None
    assert hard_filter_reason(venue("1 Star"), bib, s, today) == "not Bib Gourmand"
    assert hard_filter_reason(venue("Selected"), stars, s, today) == "no Michelin star"
    assert hard_filter_reason(venue(None), bib, s, today) == "not Bib Gourmand"
    # more stars rank higher, other things equal
    ranked = score_category(
        stars, [venue("1 Star"), venue("3 Stars"), venue("2 Stars")], s, today=today
    )
    assert [r.venue_id for r in ranked if r.rank] == ["3 Stars", "2 Stars", "1 Star"]


def test_not_a_place_and_hotel_guards(app_config: AppConfig) -> None:
    from sgfoodhunt.scoring.score import hard_filter_reason

    s, today = app_config.settings.scoring, date(2026, 10, 23)

    def reason(name: str, key: str = "restaurants_cheap") -> str | None:
        v = Venue(id="v", name=name, price_level=1)
        v.evidence = [Evidence(source_key="eatbook", url="https://x.test", category_keys=[key])]
        return hard_filter_reason(v, app_config.categories.get(key), s, today)

    for bad in (
        "(CLOSED) Error 404",
        "[Closed] Atelier GDMC X SEAL",
        "[TEMPORARILY CLOSED] Zu Chuan Hot Pot @ The Curve",
        "ChopeDeals: Save 10% at Arbora >",
        "Make reservations for afternoon tea at The Lobby Lounge",
        "Far East Plaza",
        "1",
        "North Singapore",
    ):
        assert reason(bad) == "not a place to eat"
    # section headings of a one-venue article, saved as venues
    for bad in (
        "What to order at Five Star Dim Sum",
        "How to get there?",
        "Guide to the best cafes",
    ):
        assert reason(bad) == "not a place to eat"
    for good in ("What The Fish", "Where's The Pig", "Five Star Dim Sum"):
        assert reason(good) is None
    assert "hotel" in (reason("Mandarin Oriental, Singapore") or "")
    assert (
        reason("Mandarin Oriental, Singapore", "restaurants_expensive")
        != "hotel, not a cheap or affordable place"
    )
    assert reason("Cafe Mallory") is None


def test_price_tier_uses_estimate_only_without_a_stated_price(app_config: AppConfig) -> None:
    from sgfoodhunt.scoring.score import hard_filter_reason

    s, today = app_config.settings.scoring, date(2026, 11, 22)

    def reason(key: str, level: int | None, estimate: int | None) -> str | None:
        v = Venue(id="v", name="V", price_level=level, price_estimate=estimate)
        v.evidence = [
            Evidence(source_key="eatbook", url="https://x.test", category_keys=["new_restaurants"])
        ]
        return hard_filter_reason(v, app_config.categories.get(key), s, today)

    assert reason("restaurants_affordable", None, 2) is None  # the Centro case
    assert reason("restaurants_cheap", None, 2) == "price level 2 not in this tier"
    assert reason("restaurants_cheap", 1, 2) is None  # a stated price wins over the estimate
    assert reason("restaurants_affordable", None, 0) == "no price level"  # asked, unknown
    # lists that send Telegram cards never read the estimate: a guessed 4 is not a S$640 bill
    assert reason("restaurants_4pax", None, 4) is None


def test_registry_drops_a_website_that_is_the_blogs_own_page(tmp_path: Path) -> None:
    from sgfoodhunt.http.cache import write_json

    blog = "https://blog.test/new-restaurants/"
    rows: list[dict[str, Any]] = [
        {"id": "v1", "name": "Centro", "website": "https://blog.test/outdoor-cinemas/"},
        {"id": "v2", "name": "Other", "website": "https://other.test/"},
    ]
    for r in rows:
        r["evidence"] = [{"source_key": "honeycombers", "url": blog}]
    write_json(tmp_path / "venues.json", {"next_id": 3, "venues": rows})
    reg = VenueRegistry(tmp_path / "venues.json")
    assert reg.venues["v1"].website is None and reg.venues["v2"].website == "https://other.test/"


def test_a_shared_phone_needs_the_names_to_agree(tmp_path: Path) -> None:
    """A hotel switchboard or a group hotline is shared by places that are not the same place: on
    the phone alone RISE became "Marina Bay Sands" and PS.Cafe became Jypsy (119 of 122 merges in
    the run of 2027-01-01)."""
    reg = VenueRegistry(tmp_path / "venues.json")

    def pair(n: int, kept: str, other: str) -> bool:
        """True when ``other`` joins ``kept`` on their shared phone number."""
        phone = f"+65 6000 {n:04d}"
        reg.ingest([row("sethlui", kept, phone=phone)], RUN, {"sethlui"})
        stats = reg.ingest([row("eatbook", other, phone=phone)], RUN, {"eatbook"})
        return stats.created == 0

    apart = [
        ("Marina Bay Sands", "RISE"),
        ("Jypsy", "PS.Cafe"),
        ("Tien Court", "Princess Terrace, Copthorne King’s Hotel – Cheap high tea"),
        ("Dusit Thani Laguna Singapore", "Greenhouse (Dusit Thani Laguna Singapore)"),
        ("Arbora @ Mount Faber Peak", "Dusk @ Mount Faber Park"),
        ("The Alkaff Mansion", "Wildseed Cafe @ The Alkaff Mansion – Green conservatory"),
    ]
    same = [  # a tagline or an outlet after the name, another spelling, an abbreviation
        ("Bread Yard", "Breadyard – premium selection of freshly baked brunch"),
        ("Sospiri", "Restaurant Sospiri (IOI Central Boulevard Towers)"),
        ("Lavo Italian Restaurant & Rooftop Bar", "LAVO – 57th-floor diner atop MBS"),
        ("Jiak Modern Tsechar", "Jiak Modern Tzechar @ Hillv2"),
        ("Keng Eng Kee Seafood", "KEK Seafood"),
    ]
    assert [p for i, p in enumerate(apart) if pair(i, *p)] == []
    assert [p for i, p in enumerate(same, 100) if not pair(i, *p)] == []


def test_a_shared_phone_finds_the_right_one_of_its_venues(tmp_path: Path) -> None:
    reg = VenueRegistry(tmp_path / "venues.json")
    phone = "+65 6000 0001"
    for name in ("Spago", "RISE"):
        reg.ingest([row("sethlui", name, phone=phone)], RUN, {"sethlui"})
    late = row("eatbook", "Spago Dining Room – Wolfgang Puck at MBS", phone=phone)
    assert reg.ingest([late], RUN, {"eatbook"}).created == 0
    assert [len(v.evidence) for v in reg.venues.values()] == [2, 1]


def test_a_closed_marker_counts_for_its_outlet_until_a_newer_post(tmp_path: Path) -> None:
    def post(
        source: str, day: str, postal: str | None, status: str | None = None
    ) -> dict[str, Any]:
        return row(
            source, "Atelier", postal_code=postal, business_status=status,
            extra={"published_at": day},
        )  # fmt: skip

    def status_after(*posts: dict[str, Any]) -> str | None:
        reg = VenueRegistry(tmp_path / f"{len(list(tmp_path.iterdir()))}.json")
        for p in posts:
            reg.ingest([p], RUN, {"sethlui", "eatbook"})
        reg.save()
        return next(iter(reg.venues.values())).business_status

    shut = "CLOSED_PERMANENTLY"
    opened = post("sethlui", "2026-03-01", "018974")
    assert status_after(opened, post("eatbook", "2026-06-01", "018974", shut)) == shut
    # an older post says closed, a newer one lists it: open, in whichever order they are read
    old = post("eatbook", "2025-06-01", "018974", shut)
    assert status_after(opened, old) is None and status_after(old, opened) is None
    # a closure without an address does not close the outlet we have one for
    assert status_after(opened, post("eatbook", "2026-06-01", None, shut)) is None


def test_registry_keeps_only_web_addresses_as_website(tmp_path: Path) -> None:
    """Both for venues saved before the rule and for the rows of an older run that is ranked again."""
    from sgfoodhunt.http.cache import write_json

    saved: list[dict[str, Any]] = [
        {"id": "v1", "name": "Andong Zzimdak", "website": "tel:+65 80000001", "evidence": []},
        {"id": "v2", "name": "Entrepot", "website": "/cdn-cgi/l/email-protection", "evidence": []},
    ]
    write_json(tmp_path / "venues.json", {"next_id": 3, "venues": saved})
    reg = VenueRegistry(tmp_path / "venues.json")
    reg.ingest([row("sethlui", "Porta", website="tel: 65938855")], RUN, {"sethlui"})
    assert [(v.website, v.phone) for v in reg.venues.values()] == [
        (None, "+65 8000 0001"),
        (None, None),
        (None, "+65 6593 8855"),
    ]


def test_a_cleaned_name_merges_into_the_place_already_saved(tmp_path: Path) -> None:
    from sgfoodhunt.http.cache import write_json

    def ev(url: str) -> dict[str, Any]:
        return {"source_key": "eatbook", "url": url, "category_keys": ["cafes_date"]}

    saved: list[dict[str, Any]] = [
        {"id": "v1", "name": "Cafe Kreams – Korean cafe with a canopy of leaves"},
        {"id": "v2", "name": "Micasa Kitchen & Bar", "postal_code": "238801"},
        {"id": "v3", "name": "Cafe Kreams", "postal_code": "069538", "phone": "+65 6000 0001"},
        {"id": "v4", "name": "Micasa Kitchen & Bar – 4-course meal", "postal_code": "189720"},
        {"id": "v5", "name": "Qi – House Of Sichuan"},
    ]
    for i, r in enumerate(saved, 1):
        r |= {"evidence": [ev(f"https://e.test/{i}")], "first_seen_run": f"r{i}"}
        r["last_seen_run"] = f"r{i}"
    write_json(tmp_path / "venues.json", {"next_id": 6, "venues": saved})
    reg = VenueRegistry(tmp_path / "venues.json")
    assert {v.id: v.name for v in reg.venues.values()} == {
        "v1": "Cafe Kreams",
        "v2": "Micasa Kitchen & Bar",
        "v4": "Micasa Kitchen & Bar",  # another outlet: the postal codes differ
        "v5": "Qi – House Of Sichuan",
    }
    kept = reg.venues["v1"]
    assert (kept.first_seen_run, kept.last_seen_run) == ("r1", "r3")
    assert (kept.postal_code, kept.phone) == ("069538", "+65 6000 0001")
    assert [e.url for e in kept.evidence] == ["https://e.test/1", "https://e.test/3"]
    assert "Cafe Kreams – Korean cafe with a canopy of leaves" in kept.aliases
    # a later sighting under either name finds the kept record
    rows = [row("eatbook", "Cafe Kreams – Pretty cafe"), row("sethlui", "Cafe Kreams")]
    stats = reg.ingest(rows, RUN, {"eatbook"})
    assert stats.created == 0 and len(reg.venues) == 4
    # a new place is named without the tagline; the heading stays as an alias
    reg.ingest([row("eatbook", "Cake Spade – Pastel pink cake shop")], RUN, {"eatbook"})
    new = reg.venues["v00006"]
    assert (new.name, new.aliases) == ("Cake Spade", ["Cake Spade – Pastel pink cake shop"])
