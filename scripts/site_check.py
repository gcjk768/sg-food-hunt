"""Browser regression check for the SG Food Hunt website (site/ + data/site/data.json).

    python scripts/site_check.py [URL] [--local DIR] [--perf]

URL defaults to $SGFH_SITE_URL, else http://localhost:8783 (the food-site container on the NAS); the public
address is https://foodhunt.<tailnet>.ts.net.

--local DIR serves the page from DIR (its scripts, styles and fonts too) instead of the server's copy,
so a page change can be checked against the live data before it is deployed. Only the data (live/) is
fetched from the server, by this script (see serve_local); a page file that DIR lacks is a 404, and
the check stops at once when DIR is not a copy of site/. --perf adds timings at 4x CPU throttle
(phone-like). Exit code 1 when any check fails. Needs `pip install playwright` and
`playwright install chromium`.

The last checks are about safety, not looks (see hostile): the page is given a place whose every field
is markup, and must print it as text. A new spot that prints a field of a place belongs in that walk.
"""

from __future__ import annotations

import os
import statistics
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import Page, sync_playwright

args = [a for a in sys.argv[1:] if not a.startswith("--")]
URL = (args[0] if args else os.environ.get("SGFH_SITE_URL", "http://localhost:8783")).rstrip("/")
LOCAL = Path(sys.argv[sys.argv.index("--local") + 1]) if "--local" in sys.argv else None
if LOCAL:
    args = [a for a in args if Path(a) != LOCAL]
    URL = (args[0] if args else URL).rstrip("/")
    # a mistyped DIR used to fall through to the server's files: the deployed page was checked, and it passed
    missing = [n for n in ("index.html", "app.js", "styles.css") if not (LOCAL / n).is_file()]
    if missing:
        sys.exit(f"--local {LOCAL}: no {', '.join(missing)} there. Point it at a copy of site/.")
PERF = "--perf" in sys.argv
PAGE = 30
failures: list[str] = []
errors: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail != "" else ""))
    if not ok:
        failures.append(name)


def frame(pg: Page) -> None:  # wait until the change is painted
    pg.evaluate("() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")


def rows(pg: Page) -> int:
    return pg.locator("#rows .row").count()


def settled(pg: Page, sel: str) -> str:
    """Text of sel once it stops changing (the page counts numbers up)."""
    # the count-up runs 900 ms (motion.js), so the text must hold for a full second
    return pg.evaluate(
        """async (sel) => { let last = null, since = performance.now();
      for (let i = 0; i < 60; i++) { const t = document.querySelector(sel).innerText.trim();
        if (t !== last) { last = t; since = performance.now(); } else if (performance.now() - since >= 1000) return t;
        await new Promise((r) => setTimeout(r, 100)); } return last; }""",
        sel,
    )


def count_text(pg: Page) -> str:
    return settled(pg, "#list-count")


def map_note(pg: Page) -> str:
    return pg.locator("#map-note").inner_text().strip()


def go(pg: Page, hash_: str) -> None:
    pg.evaluate(f"location.hash = {hash_!r}")
    pg.wait_for_timeout(150)
    frame(pg)


# expected numbers, worked out in the page from data.json (window.SGFH) the same way the page does
EXPECT = """(cat) => { const D = window.SGFH, c = D.categories[cat];
  const vs = c.ranked.map((r) => D.venues[r.id]);
  return { n: vs.length, coords: vs.filter((v) => v.lat != null && v.lng != null).length, worth: vs.filter((v) => v.worth).length, label: c.label }; }"""


CTYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".css": "text/css",
    ".woff2": "font/woff2",
}
_remote: dict[str, tuple[int, bytes, str]] = {}  # the server's answers, fetched once per check


def serve_local(route) -> None:
    """--local: answer every request to the site. A page file comes from DIR (sub-folders too, so a new
    font is found); one that DIR lacks is a 404, because the server's copy in its place would put the
    deployed page under test. Only the data (live/) is fetched from the server, here in Python, and
    handed over. The page must not call the server itself: Chrome gives a document that the test tool
    supplied no network address, counts it as public, and blocks its requests to a LAN address
    ("more-private address space"), which left the page without its data."""
    assert LOCAL is not None  # registered only with --local
    url = route.request.url
    rel = urlsplit(url[len(URL) :]).path.lstrip("/") or "index.html"  # the path inside the site
    f = LOCAL / rel
    if f.is_file():
        route.fulfill(
            body=f.read_bytes(), content_type=CTYPES.get(f.suffix, "application/octet-stream")
        )
        return
    if not rel.startswith("live/"):
        route.fulfill(status=404, body=b"", content_type="text/plain")
        return
    if url not in _remote:
        try:
            with urlopen(url, timeout=60) as r:
                _remote[url] = (r.status, r.read(), r.headers.get_content_type())
        except HTTPError as e:
            _remote[url] = (e.code, b"", "text/plain")
    status, body, ctype = _remote[url]
    route.fulfill(status=status, body=body, content_type=ctype)


def setup(browser, phone: bool = False, near: dict | None = None, geo: bool = False):
    gps = {
        "geolocation": {"latitude": 1.3006, "longitude": 103.8559},
        "permissions": ["geolocation"],
    }
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844} if phone else {"width": 1440, "height": 900},
        is_mobile=phone,
        has_touch=phone,
        **(gps if geo else {}),
    )
    if near:
        ctx.add_init_script(
            f"localStorage.setItem('sgfh-near', JSON.stringify({near!r}))".replace("'", '"', 0)
        )
    if LOCAL:
        # Playwright passes (route, request) to a 2+ argument handler, so the handler takes route only
        ctx.route(lambda url: url.startswith(URL + "/"), serve_local)
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    pg.on(
        "console",
        lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None,
    )
    return ctx, pg


def until(pg: Page, cond: str, ms: int = 60000) -> None:
    """Wait until the JavaScript expression cond is true. Not Page.wait_for_function: that one looks
    again with eval(), which the page's own policy refuses (no 'unsafe-eval'), so it raised EvalError
    whenever the first look came back false, which is every load slower than the first look."""
    ok = pg.evaluate(
        f"""async () => {{ for (let t = 0; t < {ms}; t += 50) {{ if ({cond}) return true;
          await new Promise((r) => setTimeout(r, 50)); }} return false; }}"""
    )
    if not ok:
        raise TimeoutError(f"not true after {ms} ms: {cond}")


def load(pg: Page, hash_: str = "#all") -> None:
    pg.goto(URL + "/" + hash_, wait_until="load")
    until(pg, "window.SGFH && document.querySelectorAll('#rows .row').length > 0")
    frame(pg)


def desktop(browser) -> None:
    ctx, pg = setup(browser)
    load(pg)
    e = pg.evaluate(EXPECT, "all")
    check("all: first page of cards", rows(pg) == min(PAGE, e["n"]), rows(pg))
    check("all: list count", count_text(pg) == f"{e['n']} places", count_text(pg))
    check("all: map count", map_note(pg) == f"{e['coords']} on the map", map_note(pg))
    check(
        "all: totals tile",
        settled(pg, "#s-places") == str(len(pg.evaluate("Object.keys(window.SGFH.venues)"))),
    )

    # every category group, and every tab inside it
    groups = pg.evaluate(
        "[...document.querySelectorAll('#groups button[data-g]')].map((b) => b.dataset.g)"
    )
    check(
        "sidebar: category mode lists",
        {"all", "restaurants", "michelin", "fine", "cafes", "hawker"} <= set(groups),
        groups,
    )
    bad = []
    for g in groups:
        pg.click(f'#groups button[data-g="{g}"]')
        frame(pg)
        cats = pg.evaluate("(g) => window.SGFH.groups.find((x) => x.key === g).categories", g)
        for i, cat in enumerate(cats):
            if i:
                pg.click(f'#tabs button[data-c="{cat}"]')
                frame(pg)
            x = pg.evaluate(EXPECT, cat)
            got = (
                rows(pg),
                count_text(pg),
                map_note(pg),
                pg.locator(f'#groups button[data-g="{g}"]').get_attribute("aria-pressed"),
            )
            want = (
                min(PAGE, x["n"]),
                f"{x['n']} places",
                f"{x['coords']} on the map" if x["coords"] else got[2],
                "true",
            )
            h = pg.evaluate("location.hash")  # a list's first tab may use the short #group form
            if got != want or not (h.startswith(f"#{g}/{cat}") or (i == 0 and h == f"#{g}")):
                bad.append((g, cat, got, want))
    check("sidebar: every list and tab renders its own places", not bad, bad[:3])

    # cuisine mode
    pg.click('#groups button[data-by="cuisine"]')
    frame(pg)
    cg = pg.evaluate(
        "[...document.querySelectorAll('#groups button[data-g]')].map((b) => b.dataset.g)"
    )
    want_c = pg.evaluate(
        "window.SGFH.cuisines.filter((c) => Object.values(window.SGFH.venues).some((v) => (v.cuisines || []).includes(c))).length"
    )
    check(
        "cuisine mode: one entry per cuisine (+ All)",
        len([g for g in cg if g.startswith("cuisine-")]) == want_c and "all" in cg,
        len(cg),
    )
    check("cuisine mode: category lists hidden", "restaurants" not in cg)
    pg.click('#groups button[data-g="cuisine-japanese"]')
    frame(pg)
    jp = pg.evaluate(
        "Object.values(window.SGFH.venues).filter((v) => (v.cuisines || []).includes('Japanese')).length"
    )
    check("cuisine: Japanese list count", count_text(pg) == f"{jp} places", count_text(pg))
    check(
        "cuisine: list title",
        pg.locator("#list-title").inner_text().strip().lower() == "japanese",
        pg.locator("#list-title").inner_text(),
    )
    check(
        "cuisine: no rank chips leak into All",
        pg.evaluate(
            "!Object.values(window.SGFH.categories).some((c) => c.derived && c.ranked.some((r) => r.score))"
        ),
    )
    pg.click('#groups button[data-by="category"]')
    frame(pg)
    check("category mode restored", pg.locator('#groups button[data-g="restaurants"]').count() == 1)

    # search
    go(pg, "#all")
    pg.fill("#q", "chicken rice")
    pg.wait_for_timeout(400)
    frame(pg)
    n_q, w_q = (
        pg.evaluate("""() => { const D = window.SGFH; const m = Object.values(D.venues).filter((v) => { const hay = [v.name, v.name_zh, ...(v.cuisine || []), ...(v.cuisines || []), v.mrt, v.district, v.region, v.address, ...(v.tags || [])].join(' ').toLowerCase();
      return ['chicken', 'rice'].every((w) => hay.includes(w)); }); return [m.length, m.filter((v) => v.worth).length]; }""")
    )
    n_all = len(pg.evaluate("Object.keys(window.SGFH.venues)"))
    check(
        "search: results match",
        count_text(pg) == f"{n_q} of {n_all} places" and rows(pg) == min(PAGE, n_q),
        (count_text(pg), n_q),
    )
    # the worth chip stays with a search: it used to hide there while its filter went on applying
    chip = pg.locator("#worth-chip")
    if chip.is_visible():
        chip.click()
        frame(pg)
        got = (count_text(pg), settled(pg, "#worth-chip"), chip.get_attribute("aria-pressed"))
        check(
            "search: worth chip filters the results",
            got == (f"{w_q} of {n_all} places", f"{w_q} worth going", "true"),
            got,
        )
        chip.click()
        frame(pg)
    else:
        check("search: worth chip filters the results", False, "the chip is hidden during a search")
    pg.fill("#q", "")
    pg.wait_for_timeout(400)
    frame(pg)
    check("search: cleared", count_text(pg) == f"{e['n']} places", count_text(pg))

    # filters, worth chip, show more
    pg.click("#worth-chip")
    frame(pg)
    check(
        "worth chip filters", count_text(pg) == f"{e['worth']} of {e['n']} places", count_text(pg)
    )
    pg.click("#f-reset")
    frame(pg)
    check(
        "filters reset",
        count_text(pg) == f"{e['n']} places" and not pg.locator("#f-worth").is_checked(),
    )
    region = pg.evaluate(
        "[...document.querySelectorAll('#f-region option')].map((o) => o.value).filter(Boolean)[0]"
    )
    pg.select_option("#f-region", region)
    frame(pg)
    n_r = pg.evaluate(
        "(r) => window.SGFH.categories.all.ranked.filter((x) => window.SGFH.venues[x.id].region === r).length",
        region,
    )
    check("region filter", count_text(pg) == f"{n_r} of {e['n']} places", (region, count_text(pg)))
    pg.click("#f-reset")
    frame(pg)
    pg.click("#more")
    frame(pg)
    check("show more adds a page", rows(pg) == min(2 * PAGE, e["n"]), rows(pg))
    check(
        "show more keeps the map count", map_note(pg) == f"{e['coords']} on the map", map_note(pg)
    )
    go(pg, "#all")

    # drawer + map popup from a card
    # the most isolated pin among the first page of cards, so a tap on it cannot land on a neighbour
    vid = pg.evaluate("""() => { const D = window.SGFH, all = Object.values(D.venues).filter((v) => v.lat != null);
      const page = [...document.querySelectorAll('#rows .row')].map((b) => D.venues[b.dataset.v]).filter((v) => v.lat != null);
      const gap = (v) => Math.min(...all.filter((w) => w !== v).map((w) => (w.lat - v.lat) ** 2 + (w.lng - v.lng) ** 2));
      return page.map((v) => [gap(v), v.id]).sort((a, b) => b[0] - a[0])[0][1]; }""")
    name = pg.evaluate("(id) => window.SGFH.venues[id].name", vid)
    pg.locator(f'#rows .row[data-v="{vid}"]').scroll_into_view_if_needed()
    pg.locator(f'#rows .row[data-v="{vid}"]').hover()
    frame(pg)
    pg.click(f'#rows .row[data-v="{vid}"]')
    pg.wait_for_timeout(400)
    check(
        "card opens the drawer",
        pg.locator("#drawer[open]").count() == 1
        and name in pg.locator("#drawer-body").inner_text(),
    )
    check("drawer link in the address bar", pg.evaluate("location.hash").endswith("/" + vid))
    check(
        "card opens its map popup",
        pg.locator(".leaflet-popup").count() == 1
        and name in pg.locator(".leaflet-popup").inner_text(),
    )
    # on a wide screen the drawer takes the place of the list: the map beside it stays in view
    check(
        "drawer leaves the map in view",
        pg.evaluate(
            """() => { const r = document.getElementById('map').getBoundingClientRect();
      return !!document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('.map-wrap'); }"""
        ),
    )
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)
    check(
        "Escape closes the drawer",
        pg.locator("#drawer[open]").count() == 0 and pg.evaluate("location.hash").count("/") == 1,
    )

    # tap the pin itself: the popup tip points at it
    tip = pg.locator(".leaflet-popup-tip").bounding_box()
    pg.click(".leaflet-popup-close-button")
    pg.wait_for_timeout(300)
    check("popup closes", pg.locator(".leaflet-popup").count() == 0)
    if tip:
        pg.mouse.click(tip["x"] + tip["width"] / 2, tip["y"] + tip["height"] + 9)
        pg.wait_for_timeout(400)
        check(
            "tapping a pin opens its popup",
            pg.locator(".leaflet-popup").count() == 1
            and name in pg.locator(".leaflet-popup").inner_text(),
        )
        check(
            "tapping a pin does not expand the map", pg.locator(".map-wrap.expanded").count() == 0
        )
        pg.click(".leaflet-popup [data-open]")
        pg.wait_for_timeout(400)
        check(
            "popup Details opens the drawer",
            pg.locator("#drawer[open]").count() == 1
            and name in pg.locator("#drawer-body").inner_text(),
        )
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(300)
    else:
        check("popup tip found", False)

    # verdict line: "#N on its list" is given a list's name only when a list here has the place at #N.
    # site.py swaps some scraped lists for hand-picked ones, and the page once printed its own rank there.
    picks = pg.evaluate("""() => { const D = window.SGFH, ranks = {}, out = {};
      for (const [k, c] of Object.entries(D.categories)) if (k !== 'all' && !c.derived) for (const r of c.ranked) (ranks[r.id] ||= []).push(r.rank);
      for (const v of Object.values(D.venues)) { const m = /^#(\\d+) on its list$/.exec(v.why); if (!m) continue;
        out[(ranks[v.id] || []).includes(Number(m[1])) ? 'named' : 'as it came'] ||= [v.id, v.why, m[1]]; }
      return out; }""")
    bad = []
    for kind, (pick, why, n) in picks.items():
        go(pg, f"#all/all/{pick}")
        got = pg.locator("#drawer-body .verdict span").inner_text().strip()
        if not (got.startswith(f"#{n} in ") if kind == "named" else got == why):
            bad.append((kind, why, got))
    check("verdict: a rank is printed only where the page shows it", not bad, bad or sorted(picks))
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)

    # deep links, theme, promos
    load(pg, f"#all/all/{vid}")
    check(
        "deep link opens the drawer",
        pg.locator("#drawer[open]").count() == 1
        and name in pg.locator("#drawer-body").inner_text(),
    )
    load(pg, "#cuisine-chinese")
    check(
        "cuisine deep link opens cuisine mode",
        pg.locator('#groups button[data-by="cuisine"][aria-pressed="true"]').count() == 1
        and pg.locator('#groups button[data-g="cuisine-chinese"][aria-pressed="true"]').count()
        == 1,
    )
    t0 = pg.evaluate("document.documentElement.dataset.theme")
    pg.click("#theme")
    pg.wait_for_timeout(600)
    t1 = pg.evaluate("document.documentElement.dataset.theme")
    check("theme toggle", t0 != t1 and t1 in ("light", "dark"), (t0, t1))
    pg.click("#theme")
    pg.wait_for_timeout(600)
    go(pg, "#promos")
    check(
        "promos view",
        pg.locator("#promos-view").is_visible() and not pg.locator("#list-view").is_visible(),
    )
    n_p = pg.evaluate(
        "Object.values(window.SGFH.venues).filter((v) => v.promo && v.lat != null && v.lng != null).length"
    )
    check(
        "promos view: the map shows the places with a deal",
        n_p == 0 or map_note(pg) == f"{n_p} on the map",
        (n_p, map_note(pg)),
    )
    go(pg, "#all")
    check("back to the list", pg.locator("#list-view").is_visible() and rows(pg) > 0)
    ctx.close()


def near_me(browser) -> None:
    # a saved place (Near me) sorts by distance and draws the "you are here" pin + radius
    ctx, pg = setup(browser, near={"lat": 1.3006, "lng": 103.8559, "label": "Bugis"})
    load(pg)
    d = pg.locator("#rows .row .dist").all_inner_texts()
    check("near me: cards show distance", len(d) == rows(pg) and rows(pg) > 0, d[:3])
    km = [float(x.split()[0]) / (1000 if x.endswith(" m") else 1) for x in d]
    check("near me: closest first", km == sorted(km), km[:5])
    check(
        "near me: no rank numbers (the list is in distance order)",
        pg.evaluate(
            "[...document.querySelectorAll('#rows .row')].every((b) => b.dataset.rank === '')"
        ),
    )
    check("near me: label shown", "Bugis" in pg.locator("#near-label").inner_text())
    # A typed place is found in the page's own data. OneMap's search answered this until it began to
    # refuse calls without a token (401), and the page then said "Nothing found" to every query.
    pg.click("#near-change")
    pg.wait_for_selector("#near-form:not([hidden])", timeout=15000)
    pg.fill("#near-q", "Orchard")
    pg.press("#near-q", "Enter")
    frame(pg)
    found = pg.locator("#near-results button").all_inner_texts()
    if found:
        pg.locator("#near-results button").first.click()
        frame(pg)
    check(
        "near me: a typed place is found and used",
        found[:1] == ["Orchard MRT"] and "Orchard MRT" in pg.locator("#near-label").inner_text(),
        found,
    )
    ctx.close()


def promos_first(browser) -> None:
    # The page opened on #promos: no list has been drawn yet, so a search or Near me has to open one.
    # Both used to draw the hidden list instead (an error, and the list's pins on the promos map).
    ctx, pg = setup(browser, geo=True)
    pg.goto(URL + "/#promos", wait_until="load")
    until(pg, "window.SGFH")
    frame(pg)
    pg.fill("#q", "chicken rice")
    pg.wait_for_timeout(400)
    frame(pg)
    check(
        "promos first: a search opens the list",
        pg.locator("#list-view").is_visible()
        and rows(pg) > 0
        and pg.evaluate("location.hash") == "#all/all",
        (rows(pg), pg.evaluate("location.hash")),
    )
    pg.fill("#q", "")
    pg.wait_for_timeout(400)
    go(pg, "#promos")
    pg.click("#near-btn")
    # GPS answers on https and localhost; elsewhere the page asks where you are
    pg.wait_for_timeout(1000)
    frame(pg)
    check(
        "promos: Near me opens the list",
        pg.locator("#list-view").is_visible()
        and (pg.locator("#near-bar").is_visible() or pg.locator("#near-form").is_visible()),
        pg.evaluate("location.hash"),
    )
    ctx.close()


def phone(browser) -> None:
    ctx, pg = setup(browser, phone=True)
    load(pg)
    pg.wait_for_timeout(1500)  # the bar slides up on load
    box = pg.locator("#groups").bounding_box()
    check(
        "phone: list bar pinned to the bottom", box and abs(box["y"] + box["height"] - 844) < 2, box
    )
    # full-screen map: its buttons must lie on top of the top bar (they were under it until 2027-01-01)
    pg.locator("#expand-btn").tap()
    pg.wait_for_timeout(400)
    on_top = pg.evaluate(
        """() => ['#expand-btn', '#near-btn', '.leaflet-control-zoom-in'].every((s) => {
      const r = document.querySelector(s).getBoundingClientRect();
      return !!document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest(s); })"""
    )
    check(
        "phone: full-screen map buttons can be tapped",
        pg.locator(".map-wrap.expanded").count() == 1 and on_top,
    )
    pg.locator("#expand-btn").tap()
    pg.wait_for_timeout(400)
    check("phone: full-screen map closes", pg.locator(".map-wrap.expanded").count() == 0)
    # Where fingers scroll the page the small map is a preview and must not take the drag: a phone, and
    # a touch tablet below the three-column width (1180 px). Above that the map is a column and pans.
    drags = {}
    for w in (390, 1024, 1280):
        pg.set_viewport_size({"width": w, "height": 844})
        frame(pg)
        drags[w] = pg.evaluate("document.getElementById('map').classList.contains('leaflet-grab')")
    pg.set_viewport_size({"width": 390, "height": 844})
    frame(pg)
    check(
        "touch: the small map leaves the drag to the page",
        drags == {390: False, 1024: False, 1280: True},
        drags,
    )
    pg.locator('#groups button[data-by="cuisine"]').tap()
    frame(pg)
    check(
        "phone: cuisine switch",
        pg.locator('#groups button[data-g="cuisine-japanese"]').count() == 1,
    )
    pg.locator('#groups button[data-g="cuisine-japanese"]').tap()
    frame(pg)
    check(
        "phone: cuisine list opens",
        pg.locator("#list-title").inner_text().strip().lower() == "japanese",
    )
    pg.locator("#rows .row").first.tap()
    pg.wait_for_timeout(400)
    check("phone: card opens the drawer", pg.locator("#drawer[open]").count() == 1)
    ctx.close()


SHIFT = """window.__shift = 0; new PerformanceObserver((l) => { for (const e of l.getEntries())
  if (!e.hadRecentInput) window.__shift += e.value; }).observe({ type: 'layout-shift', buffered: true });"""


def steady(browser) -> None:
    """The page must not move while it loads: on 2027-01-01 a chip put in after the first paint pushed
    the list down (0.15 on a phone). Read the way a phone sees it, 4x slower CPU and a 10 Mbit/s line,
    so the loading state is on screen before the data arrives. Google counts 0.1 and under as good."""
    shift = {}
    for w, h, touch in ((390, 844, True), (820, 1180, False), (1440, 900, False)):
        ctx, pg = setup(browser, phone=touch)
        pg.set_viewport_size({"width": w, "height": h})
        pg.add_init_script(SHIFT)
        cdp = ctx.new_cdp_session(pg)
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
        cdp.send("Network.enable")
        slow = {
            "offline": False,
            "latency": 100,
            "downloadThroughput": 10e6 / 8,
            "uploadThroughput": 5e6 / 8,
        }
        cdp.send("Network.emulateNetworkConditions", slow)
        load(pg)
        pg.wait_for_timeout(2500)  # the count-ups and a late font
        shift[w] = round(pg.evaluate("window.__shift"), 3)
        ctx.close()
    check("load: the page does not move while it loads", max(shift.values()) < 0.02, shift)


# Every field of a place comes from a scraped page or a model's answer, so the page must print it as
# text. Here one place gets markup in all its text and a "javascript:" address in all its links, before
# the page reads data.json. Until 2027-01-01 the pin's hover label put the name in as HTML.
POISON = """(() => { const bait = '<img src=x onerror="window.__pwn=1"><i class="pwn"></i>';
  const bad = 'javascript:window.__pwn=2//https://youtu.be/x', real = window.fetch;
  const walk = (o) => { for (const k of Object.keys(o)) { const x = o[k];
    if (typeof x === 'string') { if (k !== 'id') o[k] = /url|website/.test(k) ? bad : x + bait; }
    else if (x && typeof x === 'object') walk(x); } };
  window.fetch = async (...a) => { const r = await real(...a);
    if (!String(a[0]).includes('live/data.json')) return r;
    const d = await r.json(), v = Object.values(d.venues).find((x) => x.lat != null && x.sources.length);
    v.name = 'Zzqx ' + v.name; v.booking_url = v.website = 'x'; v.hours = { mon: [['09:00', '10:00']] };
    v.promo ||= { deal: 'x', ends: 'x', url: 'x' };
    for (const k of ['name_zh', 'summary', 'mrt', 'district', 'address', 'phone', 'hygiene', 'best_for', 'trend', 'michelin', 'price_text', 'noise']) v[k] ||= 'x';
    for (const k of ['dishes', 'tags', 'cuisine', 'mrt_lines']) v[k] = [...(v[k] || []), 'x'];
    walk(v);
    v.rating = v.reviews = bait; v.sources[0].date = '<style>'; // seven letters get through a slice(0, 7)
    d.changes.new_venues.unshift(v.id); d.run_id += bait;
    return new Response(JSON.stringify(d), { status: 200, headers: { 'Content-Type': 'application/json' } }); };
})()"""
# what the bait would leave behind: a script that ran, an element of its own, a link that is not a web address
PWNED = """() => ({ ran: window.__pwn ?? 0, nodes: document.querySelectorAll('.pwn, img[src="x"], #drawer-body style').length,
  links: [...document.querySelectorAll('a[href]')].map((a) => a.getAttribute('href')).filter((h) => !/^(https?:\\/\\/|tel:|#)/.test(h)).length })"""
# a handler written into the page, as a missed escape would do it: the page's policy must refuse to run it
INLINE = """() => new Promise((r) => { const d = document.createElement('div');
  d.innerHTML = '<img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" onload="window.__inline=1" onerror="window.__inline=1">';
  document.body.append(d); setTimeout(() => { d.remove(); r(window.__inline ?? 0); }, 400); })"""


def hostile(browser) -> None:
    mine = len(errors)
    ctx, pg = setup(browser)
    pg.add_init_script(POISON)
    load(pg)

    def as_text(sel: str) -> bool:
        return pg.locator(sel).count() == 1 and "<img src=x" in pg.locator(sel).inner_text()

    shown, left = {}, []
    pg.fill("#q", "zzqx")
    pg.wait_for_timeout(400)
    frame(pg)
    shown["row"] = as_text("#rows .row")
    pg.click("#rows .row")
    pg.wait_for_timeout(400)
    body = pg.locator("#drawer-body").inner_text()
    shown["drawer"] = pg.locator("#drawer[open]").count() == 1 and "<img src=x" in body
    shown["drawer date"] = "<style>" in body
    shown["popup"] = as_text(".leaflet-popup-content")
    left.append(pg.evaluate(PWNED))
    tip = pg.locator(".leaflet-popup-tip").bounding_box()  # it points at the pin
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)
    if tip:
        pg.click(".leaflet-popup-close-button")
        pg.wait_for_timeout(300)
        x, y = tip["x"] + tip["width"] / 2, tip["y"] + tip["height"] + 9
        pg.mouse.move(x - 60, y - 60)
        pg.wait_for_timeout(60)
        pg.mouse.move(x, y)
        pg.wait_for_timeout(300)
    shown["pin label"] = as_text(".leaflet-tooltip")
    # the label leaves the page with the mouse: look while it is there
    left.append(pg.evaluate(PWNED))
    pg.click("#near-btn")  # no GPS here: the page asks where you are
    pg.wait_for_selector("#near-form:not([hidden])", timeout=15000)
    pg.fill("#near-q", "zzqx")
    pg.press("#near-q", "Enter")
    frame(pg)
    shown["place search"] = as_text("#near-results button")
    go(pg, "#promos")
    shown["promos"] = pg.locator("#deals .deal").filter(has_text="<img src=x").count() == 1
    shown["footer"] = "<img src=x" in pg.locator("#foot").inner_text()
    left.append(pg.evaluate(PWNED))
    check("hostile data: printed as text wherever a place is shown", all(shown.values()), shown)
    check(
        "hostile data: leaves no element, no script run and no unsafe link",
        not any(v for seen in left for v in seen.values()),
        left,
    )
    policy = pg.evaluate(
        "document.querySelector('meta[http-equiv=\"Content-Security-Policy\"]')?.content || ''"
    )
    ran = pg.evaluate(INLINE)
    check(
        "security policy: a handler written into the page does not run",
        "script-src" in policy and not ran,
        f"policy {'set' if policy else 'missing'}, handler {'ran' if ran else 'refused'}",
    )
    # the bait's own noise: the browser reports the refused handler in the console
    del errors[mine:]
    ctx.close()


def perf(browser) -> None:
    ctx, pg = setup(browser)
    cdp = ctx.new_cdp_session(pg)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
    t = pg.evaluate("performance.now()")
    load(pg)
    ready = pg.evaluate("performance.now()") - t
    clicks = []
    for g in ["restaurants", "all", "cafes", "all", "michelin", "hawker", "all"]:
        clicks.append(
            pg.evaluate(
                """async (g) => { const t0 = performance.now(); document.querySelector(`#groups button[data-g="${g}"]`).click();
          await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))); return performance.now() - t0; }""",
                g,
            )
        )
        pg.wait_for_timeout(300)
    keys = []
    for word in ["chicken", ""]:
        for i in range(len(word) or 1):
            v = word[: i + 1]
            keys.append(
                pg.evaluate(
                    """async (v) => { const q = document.getElementById('q'); const t0 = performance.now(); q.value = v;
              q.dispatchEvent(new Event('input', { bubbles: true })); await new Promise((r) => setTimeout(r, 130));
              await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))); return performance.now() - t0 - 130; }""",
                    v,
                )
            )
    print(
        f"PERF (4x CPU) ready {ready:.0f} ms | list switch median {statistics.median(clicks):.0f} max {max(clicks):.0f} ms"
        f" | search render median {statistics.median(keys):.0f} max {max(keys):.0f} ms"
    )
    ctx.close()


with sync_playwright() as p:
    b = p.chromium.launch()
    print(f"site: {URL}" + (f"  (page files from {LOCAL})" if LOCAL else ""))
    desktop(b)
    near_me(b)
    promos_first(b)
    phone(b)
    steady(b)
    hostile(b)
    check("no console errors", not errors, errors[:5])
    if PERF:
        perf(b)
    b.close()
print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
