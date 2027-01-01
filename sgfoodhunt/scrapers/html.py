"""Shared HTML parsing helpers for static pages and listicle articles."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from sgfoodhunt.models import LINK_TEXT_RE, BusinessStatus, extract_phone, extract_postal_code

ADDRESS_RE = re.compile(
    r"(?:Address\s*[:：]\s*)?((?:\d{1,4}[A-Z]?\s+)?[#\w][\w\s,'.\-#/()]{4,120}?Singapore\s*\d{6})",
    re.IGNORECASE,
)
HOURS_RE = re.compile(r"(?:Opening\s+Hours?|Hours|Open)\s*[:：]\s*(.+)", re.IGNORECASE)
HOURS_STOP_RE = re.compile(
    r"\s*(?:\||Tel\b|Phone\b|Contact\b|Website\b|Address\b|Google Maps)", re.IGNORECASE
)
PRICE_RE = re.compile(r"(\${1,4})(?![\d\w])")
LEADING_NUMBER_RE = re.compile(r"^\s*(?:#?\d{1,3}[.):\-–—]?\s*)")
# a space before the sign: without it "1-for-1" was cut to "1" and "Hole-in-the-wall" to "Hole-in"
TRAILING_SEP_RE = re.compile(r"\s+[|–—-]\s*(?:best|top|the|a|an|for|our|where)\b.*$", re.IGNORECASE)
# "New menu: Maggie's", "New restaurant: Yanhuo" -> the venue name only
NEWS_PREFIX_RE = re.compile(
    r"^(?:new|just opened|now open|opening)(?:\s+[a-z]+){0,2}\s*:\s*",
    re.IGNORECASE,
)
# "Molly Tea is opening at Hillion Mall on 9 October", "Noci opens second outlet at ..." -> name
NEWS_SUFFIX_RE = re.compile(
    r"\s+(?:is\s+)?(?:opening|opens|opened|now open|reopens|launches)"
    r"(?:(?:\s+[a-z]+){0,2}?\s+(?:at|in|on|this|its|a|an|the|with|soon|today)(?:\s.*)?)?$"
    r"|\s+presents\s.*$"  # "Mo Bar presents its fourth volume"
    r"|\s+is\s+(?:a|an|the)\s+new\b.*$",  # "King of Dessert is a new dessert cafe at Sim Lim"
    re.IGNORECASE,
)
# "Cafe Kreams - Korean cafe with a canopy of leaves", "Gibson: For craft cocktail connoisseurs"
TAGLINE_SEP_RE = re.compile(r"\s+[–—-]\s+|:\s+")
WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
#: small words that a real name also writes in lower case ("Nox - Dine in the Dark")
NAME_SMALL_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "at",
        "by",
        "de",
        "du",
        "for",
        "from",
        "in",
        "la",
        "le",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
        "x",
    ]
)
# a price, quoted words, or what the old TRAILING_SEP_RE left of "1-for-1", "Value-for-money", ...
TAGLINE_RE = re.compile(r'[$“”"]|^(?:\d+|value|hole-in)$', re.IGNORECASE)
# "[Closed] X", "X (Permanently Closed)": the blogs put the marker in front as often as behind
CLOSED_MARKER_RE = re.compile(
    r"^\s*[\[(]\s*((?:temporarily |permanently )?closed)\s*[\])]\s*"
    r"|\s*[\[(]\s*((?:temporarily |permanently )?closed)\s*[\])]\s*$",
    re.IGNORECASE,
)
CJK_RE = re.compile(r"[一-鿿]{2,}")
PAREN_ZH_RE = re.compile(r"[(（]\s*([一-鿿][一-鿿\s]*)\s*[)）]")

SKIP_HEADINGS = {
    "conclusion",
    "final thoughts",
    "summary",
    "faq",
    "faqs",
    "related articles",
    "read more",
    "share this",
    "comments",
    "also read",
    "table of contents",
    "contents",
    "overview",
    "verdict",
    "the verdict",
    "photos",
    "location",
    "how to get there",
    "about the author",
}


def soup_of(html: str | bytes) -> BeautifulSoup:
    """Parse HTML. Bytes are decoded as UTF-8 when valid; otherwise bs4 sniffs the encoding."""
    if isinstance(html, bytes):
        try:
            html = html.decode("utf-8")
        except UnicodeDecodeError:
            return BeautifulSoup(html, "lxml")
    return BeautifulSoup(html, "lxml")


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def absolute_links(soup: BeautifulSoup | Tag, base_url: str, pattern: re.Pattern[str]) -> list[str]:
    """Unique absolute hrefs whose path matches ``pattern``, in document order."""
    seen: set[str] = set()
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, str(a["href"])).split("#")[0]
        if href in seen:
            continue
        if pattern.search(urlsplit(href).path):
            seen.add(href)
            out.append(href)
    return out


def json_ld_blocks(soup: BeautifulSoup | Tag) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        if isinstance(data, list):
            blocks.extend(d for d in data if isinstance(d, dict))
        elif isinstance(data, dict):
            graph = data.get("@graph")
            if isinstance(graph, list):
                blocks.extend(d for d in graph if isinstance(d, dict))
            blocks.append(data)
    return blocks


def article_published_at(soup: BeautifulSoup) -> str | None:
    """ISO date from JSON-LD, meta tags or a <time> element, if present."""
    for block in json_ld_blocks(soup):
        for key in ("datePublished", "dateCreated", "dateModified"):
            value = block.get(key)
            if isinstance(value, str) and value:
                return _normalise_date(value)
    for attrs in (
        {"property": "article:published_time"},
        {"name": "article:published_time"},
        {"property": "og:updated_time"},
        {"name": "date"},
        {"itemprop": "datePublished"},
    ):
        meta = soup.find("meta", attrs=attrs)
        if isinstance(meta, Tag) and meta.get("content"):
            return _normalise_date(str(meta["content"]))
    time_tag = soup.find("time", attrs={"datetime": True})
    if isinstance(time_tag, Tag):
        return _normalise_date(str(time_tag["datetime"]))
    return None


def _normalise_date(value: str) -> str | None:
    value = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%d %B %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value[:25] if "T" in value else value, fmt).date().isoformat()
        except ValueError:
            continue
    match = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return match.group(1) if match else None


def page_title(soup: BeautifulSoup) -> str | None:
    og = soup.find("meta", attrs={"property": "og:title"})
    if isinstance(og, Tag) and og.get("content"):
        return str(og["content"]).strip()
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return h1.get_text(" ", strip=True)
    if soup.title and soup.title.string:
        return soup.title.string.strip()
    return None


def strip_tagline(name: str) -> str:
    """ "X – cosy cafe in Bugis" -> "X". Blogs write the blurb like a sentence and a name like a
    title, so a tail is a blurb when it has a lower-case word other than "of", "the", ... A branch
    ("W Singapore – Sentosa Cove") or a longer name ("Qi – House Of Sichuan") stays. Checked on
    every stored and collected name, 2027-01-01."""
    if LINK_TEXT_RE.match(name):  # not a place at all (models.not_a_venue): keep it recognisable
        return name
    seps = [
        m
        for m in TAGLINE_SEP_RE.finditer(name)
        if name.count("(", 0, m.start()) <= name.count(")", 0, m.start())  # not "(1 - 31 Jul)"
        # "2am: dessert bar" is a whole name, "2am" is not
        and (m[0][0] != ":" or sum(c.isalpha() for c in name[: m.start()]) > 2)
    ]
    for i, sep in enumerate(seps):
        tail = name[sep.end() : seps[i + 1].start() if i + 1 < len(seps) else None].strip()
        if TAGLINE_RE.search(tail) or any(
            w[0].islower() and w not in NAME_SMALL_WORDS for w in WORD_RE.findall(tail)
        ):
            return re.sub(r"\s+review$", "", name[: sep.start()].strip()) or name
    return name


def _strip_news(name: str) -> str:
    return NEWS_SUFFIX_RE.sub("", NEWS_PREFIX_RE.sub("", name.strip())).strip() or name


def strip_news_wording(name: str) -> str:
    """ "New restaurant: X" / "X is opening at ..." / "X – cosy cafe" -> "X". Safe on stored venue names (unlike
    clean_venue_heading, which also drops a leading list number and would eat "99 Old Trees")."""
    return _strip_news(strip_tagline(NEWS_PREFIX_RE.sub("", name.strip())))


def closed_status(heading: str) -> BusinessStatus | None:
    """What a blog's closed marker on a heading or a title says about the place."""
    match = CLOSED_MARKER_RE.search(LEADING_NUMBER_RE.sub("", heading.strip()))
    if not match:
        return None
    temporary = "temporarily" in match.group(0).lower()
    return "CLOSED_TEMPORARILY" if temporary else "CLOSED_PERMANENTLY"


def clean_venue_heading(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    text = LEADING_NUMBER_RE.sub("", text)
    text = CLOSED_MARKER_RE.sub("", text)
    # a tagline stays on here: the registry names the place without it and keeps the whole heading
    # as an alias, whose words still tell the cuisine ("Cake Spade - Pastel pink cake shop")
    text = _strip_news(text)
    text = TRAILING_SEP_RE.sub("", text)
    text = re.sub(r"\s*[\[(]\s*new\s*[\])]\s*$", "", text, flags=re.I)
    return text.strip(" -–—:|")


def split_chinese_name(name: str) -> tuple[str, str | None]:
    """Split "Keng Eng Kee (琼荣记)" into ("Keng Eng Kee", "琼荣记")."""
    match = PAREN_ZH_RE.search(name)
    if match:
        zh = match.group(1).strip()
        return name[: match.start()].strip() + name[match.end() :].strip(), zh
    cjk = CJK_RE.search(name)
    if cjk and not name.strip().startswith(cjk.group(0)):
        return name[: cjk.start()].strip(" -–|"), cjk.group(0)
    return name, None


@dataclass(slots=True)
class ListicleEntry:
    name: str
    text: str
    links: list[str] = field(default_factory=list)
    address: str | None = None
    postal_code: str | None = None
    phone: str | None = None
    hours: str | None = None
    price_text: str | None = None
    name_zh: str | None = None
    business_status: BusinessStatus | None = None

    def snippet(self, limit: int = 300) -> str:
        return self.text[:limit]


def _block_text(node: Tag) -> str:
    return node.get_text(" ", strip=True)


def extract_listicle_entries(
    article: Tag,
    heading_tags: tuple[str, ...] = ("h2", "h3"),
    min_text_chars: int = 20,
) -> list[ListicleEntry]:
    """Split an article into (heading, following text) entries and pull out venue details.

    Works for the typical Singapore food listicle: one h2/h3 per venue followed by paragraphs
    that include an address line with a six digit postal code.
    """
    entries: list[ListicleEntry] = []
    headings = [
        h
        for h in article.find_all(list(heading_tags))
        if (text := _block_text(h)) and not LINK_TEXT_RE.match(text)
    ]
    for heading in headings:
        raw = _block_text(heading)
        info = ""
        if ":" in raw and extract_postal_code(raw):
            # single-venue review info line: "Name: address, Singapore 650643 | Tel | Hours"
            raw, info = (part.strip() for part in raw.split(":", 1))
        if raw.lower().strip(" :") in SKIP_HEADINGS or len(raw) > 140:
            continue
        chunks: list[str] = []
        links: list[str] = []
        for sib in heading.next_siblings:
            if isinstance(sib, Tag):
                if sib.name in heading_tags:
                    if LINK_TEXT_RE.match(_block_text(sib)):
                        continue  # a deals link above the address: still the same place
                    break
                nested = sib.find(list(heading_tags))
                if nested is not None:
                    break
                chunks.append(_block_text(sib))
                links.extend(str(a["href"]) for a in sib.find_all("a", href=True))
        text = re.sub(r"\s+", " ", " ".join(c for c in [info, *chunks] if c)).strip()
        if len(text) < min_text_chars:
            continue
        name, name_zh = split_chinese_name(clean_venue_heading(raw))
        if not name:
            continue
        addr_match = ADDRESS_RE.search(text)
        address = addr_match.group(1).strip() if addr_match else None
        hours_match = HOURS_RE.search(text)
        hours = None
        if hours_match:
            hours = HOURS_STOP_RE.split(hours_match.group(1), maxsplit=1)[0][:120].strip(" |")
        price_match = PRICE_RE.search(text)
        entries.append(
            ListicleEntry(
                name=name,
                text=text,
                links=links,
                address=address,
                postal_code=extract_postal_code(address or text),
                phone=extract_phone(text),
                hours=hours or None,
                price_text=price_match.group(1) if price_match else None,
                name_zh=name_zh,
                business_status=closed_status(raw),
            )
        )
    return entries


@dataclass(slots=True)
class FeedPost:
    url: str
    title: str
    published: datetime | None = None


def _feed_tag(item: str, tag: str) -> str:
    match = re.search(rf"<{tag}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{tag}>", item, re.DOTALL)
    return unescape(match.group(1)).strip() if match else ""


def feed_items(body: bytes) -> list[FeedPost] | None:
    """The posts of a WordPress RSS feed, or None when ``body`` is not a feed (an HTML page).
    Read with patterns, not an XML parser: only three plain tags matter, and a parser that
    resolves entities has no business on a page from the web."""
    text = body.decode("utf-8", errors="replace")
    if "<rss" not in text[:1000]:
        return None
    posts = []
    for item in re.findall(r"<item>(.*?)</item>", text, re.DOTALL):
        item = item.split("<content:encoded>", 1)[0]  # the post's own text comes last
        url = _feed_tag(item, "link")
        if not url:
            continue
        try:
            published = parsedate_to_datetime(_feed_tag(item, "pubDate"))
            if published.tzinfo is None:
                published = published.replace(tzinfo=UTC)
        except ValueError:
            published = None
        posts.append(FeedPost(url, _feed_tag(item, "title"), published))
    return posts


def looks_like_venue_entry(entry: ListicleEntry) -> bool:
    """Heuristic: an entry is a venue if it has an address, phone, hours, or a maps link."""
    if entry.postal_code or entry.phone or entry.hours:
        return True
    return any("maps" in link or "goo.gl" in link for link in entry.links)


# ---------------------------------------------------------------------------------------------
# Result "cards" on search pages (booking platforms, aggregators, review sites)
# ---------------------------------------------------------------------------------------------
@dataclass(slots=True)
class CardSelectors:
    card: str
    name: str
    link: str | None = None
    address: str | None = None
    rating: str | None = None
    review_count: str | None = None
    price: str | None = None
    cuisine: str | None = None

    @classmethod
    def from_options(cls, options: dict[str, Any], defaults: CardSelectors) -> CardSelectors:
        raw = options.get("selectors") or {}
        base = {f.name: getattr(defaults, f.name) for f in fields(defaults)}
        return cls(**{**base, **{k: v for k, v in raw.items() if k in base}})


@dataclass(slots=True)
class Card:
    name: str
    url: str | None = None
    address: str | None = None
    rating: float | None = None
    review_count: int | None = None
    price_text: str | None = None
    cuisine: list[str] = field(default_factory=list)
    text: str = ""


def _first_text(node: Tag, selector: str | None) -> str | None:
    if not selector:
        return None
    found = node.select_one(selector)
    return found.get_text(" ", strip=True) if found else None


def parse_float(text: str | None) -> float | None:
    if not text:
        return None
    match = re.search(r"\d+(?:\.\d+)?", text.replace(",", ""))
    return float(match.group(0)) if match else None


def parse_int(text: str | None) -> int | None:
    if not text:
        return None
    match = re.search(r"\d[\d,]*", text)
    return int(match.group(0).replace(",", "")) if match else None


def parse_cards(soup: BeautifulSoup | Tag, base_url: str, sel: CardSelectors) -> list[Card]:
    cards: list[Card] = []
    for node in soup.select(sel.card):
        name = _first_text(node, sel.name)
        if not name:
            continue
        link_node = node.select_one(sel.link) if sel.link else node.find("a", href=True)
        url = (
            urljoin(base_url, str(link_node["href"]))
            if isinstance(link_node, Tag) and link_node.get("href")
            else None
        )
        cuisine_text = _first_text(node, sel.cuisine)
        cards.append(
            Card(
                name=clean_venue_heading(name),
                url=url,
                address=_first_text(node, sel.address),
                rating=parse_float(_first_text(node, sel.rating)),
                review_count=parse_int(_first_text(node, sel.review_count)),
                price_text=_first_text(node, sel.price),
                cuisine=[c.strip() for c in re.split(r"[,/·•|]", cuisine_text) if c.strip()]
                if cuisine_text
                else [],
                text=node.get_text(" ", strip=True),
            )
        )
    return cards


def parse_json_ld_restaurants(soup: BeautifulSoup | Tag, base_url: str) -> list[Card]:
    """Restaurant / FoodEstablishment / LocalBusiness entries from JSON-LD, including ItemLists."""
    found: list[Card] = []

    def visit(block: dict[str, Any]) -> None:
        kind = block.get("@type")
        kinds = {kind} if isinstance(kind, str) else set(kind or [])
        if kinds & {
            "Restaurant",
            "FoodEstablishment",
            "LocalBusiness",
            "CafeOrCoffeeShop",
            "BarOrPub",
        }:
            name = block.get("name")
            if not isinstance(name, str) or not name.strip():
                return
            address = block.get("address")
            addr_text: str | None = None
            if isinstance(address, dict):
                parts = [
                    address.get("streetAddress"),
                    address.get("addressLocality"),
                    address.get("postalCode"),
                ]
                addr_text = ", ".join(str(p) for p in parts if p)
            elif isinstance(address, str):
                addr_text = address
            agg = block.get("aggregateRating") or {}
            cuisine = block.get("servesCuisine")
            found.append(
                Card(
                    name=name.strip(),
                    url=urljoin(base_url, str(block["url"])) if block.get("url") else None,
                    address=addr_text,
                    rating=parse_float(str(agg.get("ratingValue")))
                    if isinstance(agg, dict) and agg.get("ratingValue") is not None
                    else None,
                    review_count=parse_int(str(agg.get("reviewCount") or agg.get("ratingCount")))
                    if isinstance(agg, dict)
                    else None,
                    price_text=str(block["priceRange"]) if block.get("priceRange") else None,
                    cuisine=[cuisine]
                    if isinstance(cuisine, str)
                    else [str(c) for c in cuisine or []],
                    text=str(block.get("description") or ""),
                )
            )
        for item in block.get("itemListElement") or []:
            if isinstance(item, dict):
                inner = item.get("item") if isinstance(item.get("item"), dict) else item
                if isinstance(inner, dict):
                    visit(inner)

    for block in json_ld_blocks(soup):
        visit(block)
    return found
