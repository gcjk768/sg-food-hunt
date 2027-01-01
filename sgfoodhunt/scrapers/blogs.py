"""Food blogs and media: search the site, open the matching listicles, extract one venue per
heading. Adding a similar WordPress style blog needs only a small subclass (or just config
overrides via ``options``: ``article_pattern``, ``content_selectors``, ``max_articles``).
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta
from typing import ClassVar
from urllib.parse import urlsplit

from sgfoodhunt.ai.tasks import extract_listicle
from sgfoodhunt.models import ScrapeResult, SearchQuery, SourcePage, contact_fields
from sgfoodhunt.scrapers.base import BaseScraper, ScraperContext
from sgfoodhunt.scrapers.html import (
    CLOSED_MARKER_RE,
    FeedPost,
    absolute_links,
    closed_status,
    content_hash,
    extract_listicle_entries,
    feed_items,
    looks_like_venue_entry,
)

#: an article slug must name food to be opened; keeps out cruise/tour/hotel/"things to do" guides
FOOD_SLUG_RE = re.compile(
    r"(?:^|[-/])(?:food|foodie|eat|eats|eatery|eateries|restaurant|cafe|coffee|dining|dine|dinner|"
    r"lunch|buffet|hawker|brunch|dim-sum|dimsum|steamboat|hotpot|hot-pot|"
    r"(?:zi|tze|cze|tse)-char|zichar|dessert|"
    r"high-tea|tea|bakery|bakeries|bakehouse|omakase|menu|steak|steakhouse|sushi|ramen|bbq|"
    r"seafood|noodle|laksa|bistro|brasserie|kitchen|cuisine|halal|vegetarian|pizza|burger|"
    r"dumpling|kopitiam|bar|bars|supper|ice-cream|gelato|korean|japanese|chinese|thai|italian|"
    # "best-chicken-rice-singapore", "michelin-bib-gourmand-2026" name no other food word
    r"indian|western|chicken-rice|bib-gourmand)s?(?=[-/]|$)"
)
#: guides to other cities (same blogs cover JB, Bali, Phuket...) and region-wide round-ups
OVERSEAS_SLUG_RE = re.compile(
    r"(?:^|[-/])(?:asia|johor|jb|malaysia|kuala-lumpur|kl|penang|melaka|malacca|batam|bintan|bali|"
    r"seminyak|phuket|bangkok|thailand|hong-kong|taipei|taiwan|tokyo|osaka|japan|seoul|korea|"
    # 2026-12-27: the date searches (rooftop bars, dessert cafes) brought in Australian and Jeju guides.
    # Only place names that are not also a food or brand word here ("hokkaido" would drop Singapore shops).
    r"melbourne|sydney|australia|perth|brisbane|gold-coast|auckland|new-zealand|da-nang|manila|"
    r"philippines|jakarta|chiang-mai|langkawi|genting|busan|jeju)"
    r"(?=[-/]|$)"
)
#: "14 hawker stalls that closed", "X cafe closure": no recommendation of the places it names; and
#: caterers are nowhere to eat
SKIP_SLUG_RE = re.compile(r"(?:^|[-/])(?:closed|closing|closures?|catering|caterers?)(?=[-/]|$)")
#: query words too generic to show an article matches the query
_GENERIC_WORDS = frozenset(
    [
        "best",
        "top",
        "singapore",
        "sg",
        "for",
        "a",
        "an",
        "the",
        "in",
        "of",
        "and",
        "with",
        "to",
        "near",
        "new",
        "places",
        "spots",
        "guide",
        "date",
        "night",
        "couples",
        "couple",
        "family",
        "families",
        "kids",
        "weekend",
        "instagrammable",
        "tiktok",
        "viral",
        "group",
        "latest",
        "newly",
        "opened",
        "openings",
        "this",
        "month",
    ]
)
NEWNESS_QUERY_RE = re.compile(r"(?i)(?:^|\s)(?:new|newly|latest|openings?|opened)(?=\s|$)")
NEWNESS_SLUG_RE = re.compile(
    r"(?:^|[-/])(?:new|opening|openings|opened|latest|january|february|march|april|may|june|"
    r"july|august|september|october|november|december|20\d\d)(?=[-/]|$)"
)
#: food words every food listicle shares; a match on these alone says nothing about the query
_FOOD_WORDS = frozenset(["restaurant", "food", "cafe", "place", "spot", "dining", "eat", "eatery"])


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


_ZI_CHAR_RE = re.compile(r"\b(?:zi|tze|cze|tse)[\s-]?char\b")  # one dish style, four spellings


def _words(text: str) -> set[str]:
    text = _ZI_CHAR_RE.sub("zichar", text.lower())
    return {_stem(w) for w in re.findall(r"[a-z]+", text)} - _STEMMED_GENERIC


_STEMMED_GENERIC = frozenset(_stem(w) for w in _GENERIC_WORDS)


def relevant_article(url: str, query: str) -> bool:
    """A search page also links sidebar/"latest" posts that ignore the query; those came back for
    every query and put the same unrelated article in every category. Keep a link only when its
    slug names food and matches the query's distinctive words: both of them when it has two or
    more ("weekend dim sum brunch" needs dim+sum, not just "brunch"), else the one it has."""
    slug = urlsplit(url).path.lower()
    if not FOOD_SLUG_RE.search(slug) or OVERSEAS_SLUG_RE.search(slug):
        return False
    if SKIP_SLUG_RE.search(slug):
        return False
    words = _words(query)
    if not words:  # a Chinese query on an English blog: its search can't have matched anything
        return False
    if NEWNESS_QUERY_RE.search(query) and not NEWNESS_SLUG_RE.search(slug):
        return False  # "new restaurants" wants an openings roundup, not an evergreen best-of
    distinctive = words - _FOOD_WORDS or words  # "instagrammable cafe" -> {"cafe"}
    slug_words = _words(slug)
    hits = {w for w in distinctive if w in slug_words or (len(w) > 4 and w in slug)}
    return len(hits) >= min(2, len(distinctive))


_OPENING_RE = re.compile(
    r"\bnew in town\b|\bis an? new\b|\b(?:now|just|newly) open(?:ed)?\b|\bopens\b"
    r"|\bopening\b(?! hours)",
    re.IGNORECASE,
)
_NEW_PLACE_RE = re.compile(  # "New Dessert Cafe", not "New Menu At This Cafe"
    r"\bnew ((?:(?!(?:menus?|at|in|from|by|with)\b)[\w'’&-]+\s*){1,4})", re.IGNORECASE
)


def first_look(title: str | None, url: str, query: str) -> bool:
    """Is this post about one newly opened place of the query's kind? Its slug is the place's own
    name ("/king-of-dessert/"), so only the title can tell. For "new ..." queries only."""
    if not title or not NEWNESS_QUERY_RE.search(query):
        return False
    slug = urlsplit(url).path.lower() + "-" + re.sub(r"[^a-z0-9]+", "-", title.lower())
    if OVERSEAS_SLUG_RE.search(slug) or SKIP_SLUG_RE.search(slug):
        return False
    words = _words(query)
    kind = words - _FOOD_WORDS or words  # {"zichar"}, {"cafe"}
    need = min(2, len(kind))

    def names_kind(text: str) -> bool:
        return need > 0 and len(kind & _words(text)) >= need

    if _OPENING_RE.search(title):
        return names_kind(title)
    return any(names_kind(m) for m in _NEW_PLACE_RE.findall(title))


DEFAULT_CONTENT_SELECTORS = (
    "article .entry-content",
    "div.entry-content",
    "div.post-content",
    "div.article-content",
    "div.td-post-content",
    ".elementor-widget-theme-post-content",  # Elementor sites (e.g. Seth Lui) have no <article>
    "article",
    "main",
)


FEED_TTL = timedelta(hours=12)  # the blog's own feed: read once in every daily run


class ListicleBlogScraper(BaseScraper):
    key: ClassVar[str] = ""
    #: regex on the URL path identifying an article on this site
    article_pattern: ClassVar[str] = r"^/[a-z0-9-]{12,}/?$"
    content_selectors: ClassVar[tuple[str, ...]] = DEFAULT_CONTENT_SELECTORS
    #: CSS selector for the search results area; limits link discovery so nav/footer links that
    #: happen to match ``article_pattern`` are not opened. None = whole page.
    results_selector: ClassVar[str | None] = None
    heading_tags: ClassVar[tuple[str, ...]] = ("h2", "h3")
    max_articles: ClassVar[int] = 5
    #: articles whose title matches none of these words are still opened; this only orders them
    relevance_words: ClassVar[tuple[str, ...]] = (
        "best",
        "top",
        "guide",
        "places",
        "cafes",
        "restaurants",
    )

    def __init__(self, ctx: ScraperContext) -> None:
        super().__init__(ctx)
        self._posts: list[FeedPost] | None = None  # the blog's own feed, read once a run
        self._published: dict[str, datetime] = {}  # article -> date in a feed

    def _article_re(self) -> re.Pattern[str]:
        return re.compile(str(self.source.options.get("article_pattern", self.article_pattern)))

    def _content_selectors(self) -> tuple[str, ...]:
        raw = self.source.options.get("content_selectors")
        return tuple(raw) if raw else self.content_selectors

    def _max_articles(self) -> int:
        return int(self.source.options.get("max_articles", self.max_articles))

    def article_links(self, soup, search_url: str, query: str = "") -> list[str]:  # type: ignore[no-untyped-def]
        scope = self.source.options.get("results_selector", self.results_selector)
        roots = (soup.select(str(scope)) if scope else []) or [soup]
        links = list(
            dict.fromkeys(
                u for r in roots for u in absolute_links(r, search_url, self._article_re())
            )
        )
        return self._pick([u for u in links if relevant_article(u, query)], search_url)

    def _pick(self, links: list[str], search_url: str) -> list[str]:
        """The articles to open, best first."""
        # Same site only: an off-site profile link (facebook.com/<blog>) can match article_pattern,
        # and a robots.txt refusal there used to skip the whole source for the rest of the run.
        host = urlsplit(search_url).netloc
        links = [
            u
            for u in links
            if urlsplit(u).netloc == host
            and u.rstrip("/") != search_url.rstrip("/")
            and self._article_re().search(urlsplit(u).path)
        ]

        # Prefer listicle looking URLs; keep document order otherwise.
        def score(url: str) -> int:
            path = url.lower()
            return -sum(1 for w in self.relevance_words if w in path)

        return sorted(links, key=score)[: self._max_articles()]

    async def _search_links(self, url: str, text: str, result: ScrapeResult) -> list[str] | None:
        """Articles on one search page, HTML or RSS (``&feed=rss2``). None = not fetched."""
        resp = await self.fetch(url, result)
        if resp is None:
            return None
        posts = feed_items(resp.body)
        if posts is None:
            soup, page = self.read_page(url, resp)
            result.pages.append(page)
            return self.article_links(soup, url, text)
        result.pages.append(
            SourcePage(source_key=self.source.key, url=url, content_hash=content_hash(resp.text))
        )
        self._note_dates(posts)
        fits = [
            p.url
            for p in posts
            if relevant_article(p.url, text) or first_look(p.title, p.url, text)
        ]
        return self._pick(fits, url)

    def _note_dates(self, posts: list[FeedPost]) -> None:
        self._published.update({p.url: p.published for p in posts if p.published})

    async def _todays_links(self, query: SearchQuery, result: ScrapeResult) -> list[str]:
        """Posts in the blog's own feed (``options.feed_url``) that fit the query: search pages are
        cached two weeks, so without this a new round-up waits that long. A list whose only word is
        "cafe" or "restaurant" takes none: every food post would fit."""
        feed_url = str(self.source.options.get("feed_url") or "")
        if not feed_url:
            return []
        if self._posts is None:
            probe = self.new_result(query)
            resp = await self.fetch(feed_url, probe, ttl=FEED_TTL)
            self._posts = (feed_items(resp.body) if resp else None) or []
            self._note_dates(self._posts)
            result.requests_made += probe.requests_made
            result.cache_hits += probe.cache_hits
            if not self._posts:  # the searches still run
                why = probe.skipped_reason or "; ".join(probe.warnings) or "no posts in it"
                result.warnings.append(f"feed not read: {why}")
        words = _words(query.text)
        specific = bool(words - _FOOD_WORDS or NEWNESS_QUERY_RE.search(query.text))
        fits = [
            p.url
            for p in self._posts
            if (specific and relevant_article(p.url, query.text))
            or first_look(p.title, p.url, query.text)
        ]
        return self._pick(fits, feed_url)

    async def search(self, query: SearchQuery) -> ScrapeResult:
        result = self.new_result(query)
        search_url = self.search_url(query)
        links = await self._search_links(search_url, query.text, result)
        if links is None:
            return result
        # A blog's search wants every word in the post: "best cafes for a date Singapore" finds
        # nothing on Eatbook, "cafes" finds its listicles. Ask once more with only the query's own
        # words (many queries share them, so the page is cached); relevance still uses the full query.
        short = " ".join(
            w
            for w in re.findall(r"[A-Za-z]+", query.text)
            if _stem(w.lower()) not in _STEMMED_GENERIC
        )
        if not links and short and short != query.text and not result.skipped_reason:
            short_url = self.search_url(replace(query, text=short))
            links = await self._search_links(short_url, query.text, result) or []
        if not result.skipped_reason:
            links = list(dict.fromkeys([*links, *await self._todays_links(query, result)]))
        if not links:
            result.warnings.append(f"no article links found on {search_url}")
        for url in links:
            if result.skipped_reason:
                break
            article = await self.fetch_soup(url, result, fresh_after=self._published.get(url))
            if article is None:
                continue
            asoup, apage = article
            result.pages.append(apage)
            container = None
            for selector in self._content_selectors():
                container = asoup.select_one(selector)
                if container is not None:
                    break
            if container is None:
                result.warnings.append(f"no content container in {url}")
                continue
            entries = extract_listicle_entries(container, self.heading_tags)
            venue_entries = [e for e in entries if looks_like_venue_entry(e)]
            ai = self.ctx.ai
            if not venue_entries and ai is not None and ai.task_enabled("article_extraction"):
                found = extract_listicle(ai, apage.title, container.get_text(" ", strip=True))
                if found:
                    for ev in found:
                        cand = self.candidate(
                            ev.name,
                            source_ref=f"{url}#{ev.name}",
                            name_zh=ev.name_zh,
                            address=ev.address,
                            price_text=ev.price,
                            opening_hours={"text": ev.hours} if ev.hours else None,
                            snippet=ev.note,
                            confidence=max(0.5, min(1.0, ev.confidence)),
                            page=apage,
                            extra={
                                "article_title": apage.title,
                                "published_at": apage.published_at,
                                "area": ev.area,
                                "extracted_by": "ai",
                            },
                        )
                        if cand:
                            result.candidates.append(cand)
                    continue
            if entries and not venue_entries:
                result.warnings.append(f"{len(entries)} headings but no venue details in {url}")
            # "[CLOSED] Frunatic: fine dining at Orchard": the marker is about that one place
            title = apage.title or ""
            title_status = closed_status(title)
            subject = CLOSED_MARKER_RE.sub("", title).lower()
            for entry in venue_entries:
                website, phone = None, entry.phone
                for href in entry.links:
                    link, phone = contact_fields(href, phone)
                    # the blog's own links (related articles) are not the venue's site
                    if (
                        link
                        and not website
                        and urlsplit(link).netloc != urlsplit(url).netloc
                        and not re.search(r"(maps\.|goo\.gl|instagram|facebook|tiktok)", link)
                    ):
                        website = link
                cand = self.candidate(
                    entry.name,
                    source_ref=f"{url}#{entry.name}",
                    name_zh=entry.name_zh,
                    address=entry.address,
                    postal_code=entry.postal_code,
                    phone=phone,
                    website=website,
                    price_text=entry.price_text,
                    opening_hours={"text": entry.hours} if entry.hours else None,
                    snippet=entry.snippet(),
                    business_status=entry.business_status
                    or (title_status if subject.startswith(entry.name.lower()) else None),
                    page=apage,
                    extra={"article_title": apage.title, "published_at": apage.published_at},
                )
                if cand:
                    result.candidates.append(cand)
        return result


class SethLuiScraper(ListicleBlogScraper):
    key = "sethlui"
    article_pattern = r"^/[a-z0-9-]+-singapore/?$|^/[a-z0-9-]{15,}/?$"
    results_selector = ".e-loop-item"


class DanielFoodDiaryScraper(ListicleBlogScraper):
    key = "danielfooddiary"
    article_pattern = r"^/\d{4}/\d{2}/\d{2}/[a-z0-9-]+/?$"


class MissTamChiakScraper(ListicleBlogScraper):
    key = "misstamchiak"
    article_pattern = r"^/[a-z0-9-]{10,}/?$"


class TimeOutScraper(ListicleBlogScraper):
    key = "timeout"
    article_pattern = (
        r"^/singapore/(?:restaurants|bars|things-to-do|food-and-drink|cafes)/[a-z0-9-]+/?$"
    )
    content_selectors = ("div[data-testid='article-body']", "article", "main")


class HoneycombersScraper(ListicleBlogScraper):
    key = "honeycombers"
    article_pattern = r"^/singapore/[a-z0-9-]{10,}/?$"


class TheSmartLocalScraper(ListicleBlogScraper):
    key = "thesmartlocal"
    article_pattern = r"^/read/[a-z0-9-]+/?$"


class SassyMamaScraper(ListicleBlogScraper):
    key = "sassymama"
    article_pattern = r"^/[a-z0-9-]{10,}/?$"


class TatlerDiningScraper(ListicleBlogScraper):
    key = "tatler"
    article_pattern = r"^/dining/[a-z0-9-]+/[a-z0-9-]+/?$"
    content_selectors = ("div.article-body", "article", "main")


class EatbookScraper(ListicleBlogScraper):
    key = "eatbook"
    article_pattern = r"^/[a-z0-9-]{10,}/?$"
