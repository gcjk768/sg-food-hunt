"""The website: one ``data/site/data.json`` for the static page in ``site/``.

Built after every run (and by ``sgfh site``). The page is plain HTML/CSS/JS served by an nginx
container that mounts ``site/`` and ``data/site/`` (see docker-compose.yml, ``food-site``), the same
shape as the property site. Only venues that hold a rank in some list are included, grouped the way
people actually ask the question: cafes, zi char, hawker, dinner for four, special occasions, new.
"""

from __future__ import annotations

import http.server
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sgfoodhunt.config import AppConfig
from sgfoodhunt.diff import _load_scores, _load_venues, michelin_award, verdict
from sgfoodhunt.enrich.mrt import nearest_station
from sgfoodhunt.http.cache import read_json, write_json
from sgfoodhunt.occasion import is_buffet
from sgfoodhunt.promos import PROMOS_FILE
from sgfoodhunt.storage.runs import RunStore

log = logging.getLogger(__name__)
SITE_DIR = "site"  # under data_dir
DATA_FILE = "data.json"
MAX_SOURCES = 6
MICHELIN_TABS = [  # (tab key, label, the venue's stored award)
    ("michelin_3", "3 Michelin stars", "3 Stars"),
    ("michelin_2", "2 Michelin stars", "2 Stars"),
    ("michelin_1", "1 Michelin star", "1 Star"),
    ("michelin_star", "Michelin-starred (stars not stated)", "Star"),
]
CURATED_FILE = (
    "curated.json"  # in the config dir: hand-picked dishes, plus venues the scrapers don't list
)
NEW_DAYS = 14  # a venue first seen this recently is new, unless the tool itself was new then
# ...and only when its earliest dated article is this recent: "first seen" alone badged 464 places,
# 356 of them first written up over a year before (2027-01-01)
NEW_ARTICLE_DAYS = 60
PROMO_MAX_AGE_DAYS = 21  # a promo search with no answer keeps the last file; three misses = stale

# How the lists are grouped on the page: (key, label, Phosphor icon, category keys). A category
# may sit in two groups (new cafes are cafes and new). Groups with no scored category are dropped.
GROUPS: list[tuple[str, str, str, list[str]]] = [
    (
        "restaurants",
        "Restaurants",
        "fork-knife",
        ["restaurants_cheap", "restaurants_affordable", "restaurants_expensive"],
    ),
    (
        "michelin",
        "Michelin",
        "medal",
        ["michelin_3", "michelin_2", "michelin_1", "michelin_star", "michelin_bib"],
    ),
    ("fine", "Fine dining", "wine", ["fine_dining"]),
    (
        "cafes",
        "Cafes & brunch",
        "coffee",
        ["cafes_date", "brunch_date", "new_cafes", "hightea_dessert_date"],
    ),
    ("zichar", "Zi char", "cooking-pot", ["zichar_family", "new_zichar"]),
    ("hawker", "Hawker", "bowl-food", ["hawker_family"]),
    (
        "dinner",
        "Dinner for 4",
        "users-four",
        [
            "restaurants_4pax",
            "family_weekend",
            "dimsum_family",
            "steamboat_family",
            "private_room_family",
            "family_occasion",
        ],
    ),
    ("date", "Dates", "heart", ["dates", "restaurants_date", "rooftop_waterfront_date"]),
    (
        "occasion",
        "Special occasions",
        "confetti",
        ["occasion_4pax", "occasion_valentines", "occasion_anniversary", "occasion_birthday"],
    ),
    ("new", "New openings", "sparkle", ["new_cafes", "new_zichar", "new_restaurants"]),
    ("izakaya", "Izakaya", "beer-stein", ["izakaya"]),
]
# hand-picked lists in curated.json: (key, label, icon, id prefix for the site-only venues, scraped
# category whose finds join the list, regex a find must match to belong to it)
CURATED_LISTS = [
    (
        "izakaya",
        "Izakaya",
        "beer-stein",
        "x",
        "izakaya_hunt",
        r"izakaya|yakitori|robata|sake|shochu",
    ),
    (
        "ice_cream",
        "Ice cream",
        "ice-cream",
        "y",
        "icecream_hunt",
        r"ice.?cream|gelat|soft.?serve|creamery|sorbet|frozen",
    ),
    ("omakase", "Omakase", "fish", "o", "omakase_hunt", r"omakase|kaiseki|kappo|chef.?s table"),
]
# "By cuisine" tabs: (label, pattern). The scrapers rarely fill cuisine, so it is worked out from
# the place's own words (name, cuisine, summary, dishes, tags); a place may have several. The page
# builds the tabs itself (site/app.js) so they never count as a rank.
CUISINES = [
    ("Japanese", r"japanese|sushi|sashimi|omakase|ramen|udon|\bsoba\b|izakaya|yakitori|yakiniku|"
     r"tempura|tonkatsu|donburi|kaiseki|unagi|teppanyaki|robata"),
    ("Chinese", r"chinese|cantonese|szechuan|sichuan|hokkien|teochew|hakka|hainanese|dim sum|"
     r"dumpling|xiao long bao|zi ?char|peking duck|roast duck|char siew|wonton|\bmala\b|hot ?pot|"
     r"steamboat|bak kut teh|congee"),
    ("Korean", r"korean|kimchi|bibimbap|bulgogi|tteok|soju"),
    ("Thai", r"\bthai\b|tom yum|pad thai|som tam|boat noodle"),
    ("Vietnamese", r"vietnam|\bpho\b|banh mi|bun cha"),
    ("Indian", r"indian|biryani|briyani|prata|naan|tandoori|masala|dosa|thosai|banana leaf|"
     r"fish head curry"),
    ("Malay & Indonesian", r"\bmalay|\bnasi\b|satay|rendang|indonesian|mee rebus|mee soto|"
     r"ayam penyet"),
    ("Peranakan", r"peranakan|nyonya|nonya|buah keluak|kueh"),
    ("Local & hawker", r"hawker|food cent(?:re|er)|kopitiam|chicken rice|char kway teow|hokkien mee|"
     r"bak chor mee|carrot cake|kaya toast|laksa|rojak|prawn mee|fishball|wanton mee|singaporean"),
    ("Italian", r"italian|pasta|pizz|trattoria|osteria|risotto|tiramisu"),
    ("French", r"french(?! toast)|bistro|brasserie|cr[eê]perie|patisserie"),
    ("Spanish", r"spanish|tapas|paella"),
    ("Mexican", r"mexican|\btacos?\b|burrito|quesadilla"),
    ("Mediterranean & Middle Eastern", r"mediterranean|greek|taverna|lebanese|turkish|kebab|mezze|"
     r"hummus|shawarma|falafel|persian|middle eastern"),
    ("Western", r"western|steak|burger|\bbbq\b|barbecue|fish (?:and|&) chips|rotisserie|smokehouse"),
    ("Seafood", r"seafood|chill?i crab|pepper crab|lobster|oyster"),
    ("Desserts", r"dessert|ice cream|gelato|soft serve|waffle|bingsu|patisserie|pastr(?:y|ies)|"
     r"sorbet|frozen yogurt|chocolate|cheesecake|cake shop"),
]  # fmt: skip


def _cuisines(row: dict[str, Any], aliases: list[str] | None = None) -> list[str]:
    """The ``CUISINES`` labels a site row matches, in that order. ``aliases`` are the headings it
    was found under: "Cake Spade - Pastel pink cake shop" says more than the name."""
    blob = " ".join(
        [
            row["name"],
            *(aliases or []),
            *row["cuisine"],
            row["summary"] or "",
            *row["dishes"],
            *row["tags"],
        ]
    )
    return [label for label, rx in CUISINES if re.search(rx, blob, re.I)]


def _run_time(run_id: str) -> datetime | None:
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z", run_id or "")
    if not m:
        return None
    y, mo, d, h, mi, s = (int(g) for g in m.groups())
    return datetime(y, mo, d, h, mi, s, tzinfo=UTC)


def _current_promos(raw: dict[str, Any], run_at: datetime | None) -> dict[str, dict[str, Any]]:
    """The saved deals still worth showing at ``run_at``: nothing from a file older than
    PROMO_MAX_AGE_DAYS, no deal past its own end date."""
    promos: dict[str, dict[str, Any]] = raw.get("promos") or {}
    if not run_at:
        return promos
    try:
        if run_at - datetime.fromisoformat(raw["found_at"]) > timedelta(days=PROMO_MAX_AGE_DAYS):
            return {}
    except (KeyError, TypeError, ValueError):
        pass  # no readable date on the file: the end dates still apply
    day = run_at.date().isoformat()
    return {n: p for n, p in promos.items() if not p.get("ends") or str(p["ends"])[:10] >= day}


def _curated(config: AppConfig) -> dict[str, Any]:
    path = config.config_dir / CURATED_FILE
    return read_json(path) if path.exists() else {}


def _curated_row(x: dict[str, Any], vid: str, why: str) -> dict[str, Any]:
    """A site row for a hand-picked venue (``CURATED_LISTS`` in curated.json); the nearest MRT comes
    from its coordinates. It counts as worth going: it was picked for being well liked."""
    lat, lng = x.get("lat"), x.get("lng")
    mrt = nearest_station(lat, lng)[0] if lat and lng else None
    src = x.get("source") or {}
    return {
        "id": vid, "name": x["name"], "name_zh": None, "address": x.get("address"),
        "postal_code": x.get("postal_code"), "district": None, "region": x.get("region"),
        "lat": lat, "lng": lng, "mrt": mrt.name if mrt else None,
        "mrt_lines": list(mrt.lines) if mrt else [], "cuisine": x.get("cuisine") or [],
        "price_level": None, "price_text": x.get("price_text"), "per_pax": x.get("per_pax"),
        "rating": None, "reviews": None, "michelin": None, "hygiene": None, "status": None,
        "halal": False, "kids": False, "private_room": False, "buffet": False, "tags": [],
        "hours": None, "open_weekends": None, "booking_url": x.get("booking_url"),
        "website": x.get("website"), "phone": x.get("phone"), "summary": x.get("summary"),
        "best_for": None, "dishes": x.get("dishes") or [], "aspects": {}, "noise": None,
        "trend": None, "first_seen": None, "new": False, "worth": True,
        "why": why, "promo": None,
        "sources": [{"source": src.get("title") or "Curated", "title": src.get("title") or "Curated",
                     "url": src["url"], "date": None}] if src.get("url") else [],
    }  # fmt: skip


def _sources(config: AppConfig, v: dict[str, Any]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out = []
    for e in v.get("evidence") or []:
        url = e.get("url")
        if not url or url in seen:
            continue
        seen.add(url)
        key = e.get("source_key") or ""
        label = config.sources.get(key).name if _has_source(config, key) else key
        out.append(
            {
                "source": label,
                "title": e.get("title") or label,
                "url": url,
                "date": e.get("published_at"),
            }
        )
    out.sort(key=lambda s: s.get("date") or "", reverse=True)
    return out[:MAX_SOURCES]


def _has_source(config: AppConfig, key: str) -> bool:
    try:
        config.sources.get(key)
    except KeyError:
        return False
    return True


def _venue_row(
    config: AppConfig,
    v: dict[str, Any],
    tops: list[tuple[int, str]],
    new: bool,
    promo: dict[str, Any] | None,
    dishes: list[str] | None = None,
) -> dict[str, Any]:
    g = (v.get("ratings") or {}).get("google_places") or {}
    worth, why = verdict(v, tops)
    level = v.get("price_level") or v.get("price_estimate") or None
    per_pax = config.settings.scoring.price_per_pax_sgd.get(level or 0)
    flags = v.get("flags") or {}
    return {
        "id": v["id"],
        "name": v["name"].strip(" .·-"),  # a scraper sometimes keeps a list bullet
        "name_zh": v.get("name_zh"),
        "address": v.get("address"),
        "postal_code": v.get("postal_code"),
        "district": v.get("district"),
        "region": v.get("region"),
        "lat": v.get("lat"),
        "lng": v.get("lng"),
        "mrt": v.get("nearest_mrt"),
        "mrt_lines": v.get("mrt_lines") or [],
        "cuisine": v.get("cuisine") or [],
        "price_level": level,
        "price_est": bool(level) and not v.get("price_level"),  # the model's guess, not a source
        "price_text": (v.get("price_text") or "").strip(" ·|") or None,
        "per_pax": per_pax,
        "rating": g.get("rating"),
        "reviews": g.get("review_count"),
        "michelin": michelin_award(v),
        "hygiene": v.get("hygiene_grade"),
        "status": v.get("business_status"),
        "halal": bool(flags.get("halal")),
        "kids": bool(flags.get("kid_friendly")),
        "private_room": bool(flags.get("private_room")),
        "buffet": is_buffet(v),
        "tags": v.get("ambience_tags") or [],
        "hours": v.get("hours"),
        "open_weekends": v.get("open_weekends"),
        "booking_url": v.get("booking_url"),
        "website": v.get("website"),
        "phone": v.get("phone"),
        "summary": v.get("summary"),
        "best_for": v.get("best_for"),
        "dishes": v.get("ai_dishes") or dishes or [],
        "aspects": v.get("aspects") or {},
        "noise": v.get("noise_level"),
        "trend": v.get("rating_trend"),
        "first_seen": v.get("first_seen_run"),
        "new": new,
        "worth": worth,
        "why": why,
        "sources": _sources(config, v),
        "promo": promo,
    }


def build_site_data(
    config: AppConfig, store: RunStore, run_id: str | None = None
) -> dict[str, Any]:
    """Everything the page needs, for the latest scored run (or ``run_id``)."""
    if run_id is None:
        runs = [r for r in store.list_runs() if (store.run_dir(r.run_id) / "scores.json").exists()]
        if not runs:
            raise FileNotFoundError("no scored run yet")
        run_id = runs[-1].run_id
    run_dir = store.run_dir(run_id)
    scores, venues = _load_scores(run_dir), _load_venues(run_dir)
    registry_path = config.resolve(config.settings.paths.data_dir) / "venues.json"
    ranked_ids = {s["venue_id"] for scored in scores.values() for s in scored if s.get("rank")}
    if (
        ranked_ids - set(venues) and registry_path.exists()
    ):  # price tiers rank older registry venues
        for v in read_json(registry_path).get("venues", []):
            if v["id"] in ranked_ids and v["id"] not in venues:
                venues[v["id"]] = v
    record = store.load_run(run_id)
    labels = {c.key: c for c in config.categories.categories}
    data_dir = config.resolve(config.settings.paths.data_dir)
    promos_raw = read_json(data_dir / PROMOS_FILE) if (data_dir / PROMOS_FILE).exists() else {}
    run_at = _run_time(run_id)
    promos = _current_promos(promos_raw, run_at)
    all_runs = store.list_runs()
    bootstrap = all_runs[0].run_id if all_runs else None  # first run saw everything "new"
    curated = _curated(config)
    popular: dict[str, list[str]] = curated.get("dishes") or {}
    closed_path = data_dir / "closed.json"  # found by the weekly check (sgfoodhunt/recheck.py)
    found_closed = read_json(closed_path).get("closed") or {} if closed_path.exists() else {}
    # closed, moved or not a place to eat: kept off every list
    hide = set(curated.get("hide") or []) | set(found_closed)

    categories: dict[str, Any] = {}
    tops: dict[str, list[tuple[int, str]]] = {}
    new_ids: set[str] = set()
    for key, scored in scores.items():
        cat = labels.get(key)
        if cat is None:
            continue  # switched off since this run was scored
        ranked = []
        for s in scored:
            if (
                not s.get("rank")
                or s.get("excluded_reason")
                or s.get("hidden")
                or s["venue_id"] not in venues
                or venues[s["venue_id"]]["name"].strip(" .·-") in hide
            ):
                continue
            ranked.append(
                {
                    "id": s["venue_id"],
                    "rank": s["rank"],
                    "score": round(s["score"], 3),
                    "components": s.get("components") or {},
                    "adjustments": s.get("adjustments") or {},
                }
            )
            tops.setdefault(s["venue_id"], []).append((s["rank"], cat.display_name))
            if key.startswith("new_"):
                new_ids.add(s["venue_id"])
        ranked.sort(key=lambda r: r["rank"])
        categories[key] = {
            "key": key,
            "label": cat.display_name,
            "group": cat.group,
            "party_size": cat.party_size,
            "new": key.startswith("new_"),
            "digest_only": cat.digest_only,
            "ranked": ranked,
        }

    # the Michelin stars list is shown as one tab per level, each in the list's own order
    if "michelin_stars" in categories:
        base = categories.pop("michelin_stars")
        for key, label, award in MICHELIN_TABS:
            rows = [dict(r) for r in base["ranked"] if venues[r["id"]].get("michelin") == award]
            for i, r in enumerate(rows, 1):
                r["rank"] = i
            if rows:
                categories[key] = {**base, "key": key, "label": label, "ranked": rows}

    groups = []
    for gkey, glabel, icon, keys in GROUPS:
        present = [k for k in keys if k in categories]
        if present:
            groups.append({"key": gkey, "label": glabel, "icon": icon, "categories": present})

    out_venues: dict[str, Any] = {}
    for vid, pairs in tops.items():
        v = venues[vid]
        seen = _run_time(v.get("first_seen_run") or "")
        recent = bool(run_at and seen and run_at - seen <= timedelta(days=NEW_DAYS))
        since = (run_at - timedelta(days=NEW_ARTICLE_DAYS)).date().isoformat() if run_at else ""
        dated = (v.get("earliest_evidence") or "")[:10] >= since  # ISO dates compare as text
        new = vid in new_ids or (recent and dated and v.get("first_seen_run") != bootstrap)
        out_venues[vid] = _venue_row(
            config, v, pairs, new, promos.get(v["name"]), popular.get(v["name"])
        )

    # hand-picked lists (curated.json): outlets with full entries plus any scraped venue named by id
    for key, label, icon, prefix, hunt_key, hunt_re in CURATED_LISTS:
        picked: list[str] = []
        for i, x in enumerate(curated.get(key) or []):
            if x.get("id"):  # an id picks a venue the scrapers already know
                if x["id"] in out_venues:
                    picked.append(x["id"])
                continue
            vid = f"{prefix}{i + 1:03d}"
            out_venues[vid] = _curated_row(x, vid, f"well-liked {label.lower()} pick")
            picked.append(vid)
        # what the weekly scrape finds joins the list when it is plainly that kind of place
        hunt = categories.pop(hunt_key, None)
        names = {out_venues[v]["name"].lower() for v in picked}
        for r in (hunt or {}).get("ranked", []):
            v = out_venues[r["id"]]
            headings = venues[r["id"]].get("aliases") or []
            blob = " ".join([v["name"], *headings, *v["cuisine"], v["summary"] or "", *v["dishes"]])
            if (
                r["id"] not in picked
                and v["name"].lower() not in names
                and re.search(hunt_re, blob, re.I)
            ):
                picked.append(r["id"])
        if picked:
            categories[key] = {
                "key": key, "label": label, "group": key, "party_size": 2,
                "new": False, "digest_only": True,
                "ranked": [{"id": vid, "rank": r, "score": 0, "components": {}, "adjustments": {}}
                           for r, vid in enumerate(picked, 1)],
            }  # fmt: skip
            groups.append({"key": key, "label": label, "icon": icon, "categories": [key]})
    for vid, row in out_venues.items():
        row["cuisines"] = _cuisines(row, (venues.get(vid) or {}).get("aliases"))

    diff_path = run_dir / "diff.json"
    diff = read_json(diff_path) if diff_path.exists() else {}
    prev_id = diff.get("prev_run_id")
    prev_keys = set(_load_scores(store.run_dir(prev_id))) if prev_id else set()
    entered = [
        {"category": c["key"], "label": c["display_name"], "id": e["venue_id"], "rank": e["rank"]}
        for c in diff.get("categories") or []
        for e in c.get("entered") or []
        if e["venue_id"] in out_venues and c["key"] in categories and c["key"] in prev_keys
    ]
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "run_id": run_id,
        "run_finished_at": record.finished_at,
        "prev_run_id": diff.get("prev_run_id"),
        "groups": groups,
        "categories": categories,
        "venues": out_venues,
        "cuisines": [label for label, _ in CUISINES],
        "changes": {
            "entered": entered,
            "new_venues": [
                n["venue_id"] for n in diff.get("new_venues") or [] if n["venue_id"] in out_venues
            ],
        },
        "promos": {"found_at": promos_raw.get("found_at"), "count": len(promos)},
        "sources": sorted({s["source"] for v in out_venues.values() for s in v["sources"]}),
    }


def build_site(config: AppConfig, store: RunStore, run_id: str | None = None) -> Path:
    """Write ``data/site/data.json`` and return its path."""
    data = build_site_data(config, store, run_id)
    path = config.resolve(config.settings.paths.data_dir) / SITE_DIR / DATA_FILE
    write_json(path, data)
    log.info(
        "site data: %d venues in %d lists -> %s", len(data["venues"]), len(data["categories"]), path
    )
    return path


def serve_site(site_dir: Path, data_dir: Path, port: int) -> None:
    """Local preview with the standard library: ``site/`` at ``/`` and ``data/site/`` at ``/live/``,
    the same paths nginx serves on the NAS."""
    live = data_dir / SITE_DIR

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(site_dir), **kwargs)

        def translate_path(self, path: str) -> str:
            if path.startswith("/live/"):
                return str(live / path[len("/live/") :].split("?")[0])
            return super().translate_path(path)

        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-cache")
            super().end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            log.debug(format, *args)

    with http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler) as httpd:
        print(f"SG Food Hunt site: http://localhost:{port}/  (Ctrl+C to stop)")
        httpd.serve_forever()
