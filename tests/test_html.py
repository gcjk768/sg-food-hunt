from __future__ import annotations

import re

import pytest

from sgfoodhunt.scrapers.html import (
    CardSelectors,
    absolute_links,
    article_published_at,
    clean_venue_heading,
    closed_status,
    extract_listicle_entries,
    feed_items,
    looks_like_venue_entry,
    page_title,
    parse_cards,
    parse_json_ld_restaurants,
    soup_of,
    split_chinese_name,
    strip_news_wording,
)
from tests.conftest import fixture_text


def test_listicle_extraction() -> None:
    soup = soup_of(fixture_text("blog_article.html"))
    container = soup.select_one("div.entry-content")
    assert container is not None
    entries = extract_listicle_entries(container)
    names = [e.name for e in entries]
    assert names == [
        "Tiong Bahru Bakery",
        "Keng Eng Kee Seafood",
        "Editor's pick",
        "Some Cafe Without Details",
    ]
    tbb, kek = entries[0], entries[1]
    assert tbb.postal_code == "160056" and tbb.phone == "+65 6220 3430"
    assert tbb.hours == "7.30am to 8pm daily"
    assert "https://www.tiongbahrubakery.com" in tbb.links
    assert kek.name_zh == "琼荣记海鲜" and kek.postal_code == "150124" and kek.price_text == "$$"
    venues = [e for e in entries if looks_like_venue_entry(e)]
    assert [e.name for e in venues] == ["Tiong Bahru Bakery", "Keng Eng Kee Seafood"]


def test_article_metadata() -> None:
    soup = soup_of(fixture_text("blog_article.html"))
    assert article_published_at(soup) == "2026-03-14"
    assert page_title(soup) == "10 Best Romantic Cafes In Singapore For Your Next Date"


def test_clean_venue_heading() -> None:
    assert clean_venue_heading("#3. Luna Rooftop – best views in town") == "Luna Rooftop"
    assert clean_venue_heading("12) Kok Sen (Closed)") == "Kok Sen"
    assert clean_venue_heading("  Ah   Hua  ") == "Ah Hua"
    # the blogs put the marker in front as often as behind (all four are live headings, 2027-01-01)
    assert clean_venue_heading("[Closed] Atelier GDMC X SEAL") == "Atelier GDMC X SEAL"
    assert clean_venue_heading("3. (CLOSED) Error 404") == "Error 404"
    assert clean_venue_heading("(Temporarily Closed) Brown Butter") == "Brown Butter"
    # Eatbook closes a one-place post with "<name> is a new <kind> at <where>"
    assert clean_venue_heading(
        "King of Dessert is a new Chinese dessert cafe at Sim Lim Square"
    ) == ("King of Dessert")


def test_a_closed_marker_becomes_the_business_status() -> None:
    assert closed_status("[Closed] Atelier GDMC X SEAL") == "CLOSED_PERMANENTLY"
    assert closed_status("12) Kok Sen (Permanently Closed)") == "CLOSED_PERMANENTLY"
    assert (
        closed_status("[TEMPORARILY CLOSED] Zu Chuan Hot Pot @ The Curve") == "CLOSED_TEMPORARILY"
    )
    assert closed_status("Closed Door Bar") is None and closed_status("Kok Sen") is None
    soup = soup_of(
        "<div><h2>1. [Closed] Atelier GDMC X SEAL</h2>"
        "<p>It shut in 2026. Address: 6 Bayfront Avenue, Singapore 018974</p>"
        "<h2>2. Kok Sen</h2><p>Still frying. Address: 4 Keong Saik Road, Singapore 089110</p></div>"
    )
    gone, here = extract_listicle_entries(soup)
    assert (gone.name, gone.business_status) == ("Atelier GDMC X SEAL", "CLOSED_PERMANENTLY")
    assert (here.name, here.business_status) == ("Kok Sen", None)


def test_feed_items_reads_a_wordpress_feed() -> None:
    posts = feed_items(fixture_text("blog_feed.txt").encode())
    assert posts is not None and [p.url.rsplit("/", 2)[1] for p in posts] == [
        "slurp-house-diy-noodles-bugis",
        "best-romantic-cafes-singapore",
        "best-romantic-cafes-johor-bahru",
        "about-us",
    ]  # the link inside a post's own text is not a post
    assert posts[0].title == "New in town: Slurp House – the first DIY noodle cafe in Bugis"
    assert posts[0].published is not None and posts[0].published.isoformat() == (
        "2026-12-31T04:00:00+00:00"
    )
    assert posts[2].published is None and posts[3].published is None  # bad date, no date
    assert feed_items(fixture_text("blog_search.html").encode()) is None  # an HTML search page
    assert feed_items(b'<?xml version="1.0"?><rss version="2.0"><channel></channel></rss>') == []


def test_split_chinese_name() -> None:
    assert split_chinese_name("Keng Eng Kee (琼荣记)") == ("Keng Eng Kee", "琼荣记")
    assert split_chinese_name("Kok Sen 国成") == ("Kok Sen", "国成")
    assert split_chinese_name("Plain Name") == ("Plain Name", None)


def test_absolute_links_dedup_and_pattern() -> None:
    soup = soup_of(fixture_text("blog_search.html"))
    links = absolute_links(
        soup, "https://example-blog.test/?s=x", re.compile(r"^/[a-z0-9-]{12,}/?$")
    )
    assert links == [
        "https://example-blog.test/best-romantic-cafes-singapore/",
        "https://example-blog.test/best-zi-char-restaurants-singapore/",
        "https://example-blog.test/hawker-guide-to-tiong-bahru/",
    ]


def test_parse_cards_with_selectors() -> None:
    soup = soup_of(fixture_text("chope_search.html"))
    sel = CardSelectors(
        card="div.restaurant-card",
        name="h3",
        link="a",
        address=".restaurant-address",
        rating=".rating",
        review_count=".reviews",
        price=".price",
        cuisine=".cuisine",
    )
    cards = parse_cards(soup, "https://www.chope.co/x", sel)
    assert [c.name for c in cards] == ["Sky Garden Grill", "Mum's Kitchen 妈妈厨房"]
    first = cards[0]
    assert first.url == "https://www.chope.co/singapore-restaurants/sky-garden-grill"
    assert first.rating == 4.5 and first.review_count == 1203 and first.price_text == "$$$$"
    assert first.cuisine == ["Western", "Grill"]


def test_parse_json_ld_restaurants() -> None:
    soup = soup_of(fixture_text("quandoo_search.html"))
    cards = parse_json_ld_restaurants(soup, "https://www.quandoo.sg/en/result")
    assert [c.name for c in cards] == ["Luna Rooftop", "Ah Hua Zi Char"]
    luna = cards[0]
    assert luna.url == "https://www.quandoo.sg/en/place/luna-rooftop-12345"
    assert luna.address == "1 Fullerton Road, Singapore, 049213"
    assert luna.rating == 4.6 and luna.review_count == 812 and luna.cuisine == ["Italian"]
    assert cards[1].cuisine == ["Chinese", "Seafood"]


def test_a_deal_heading_stays_inside_the_places_own_entry() -> None:
    """Seth Lui puts a deals link in an h3 above the address. It took the address for itself, so the
    list showed "ChopeDeals: Save up to 30% at PORTA >" and Porta was lost (found 2027-01-01)."""
    deal = "<h3><a href='https://shop.chope.co/products/porta'>{}</a></h3>"
    soup = soup_of(
        "<article><h2>2. Porta</h2><p>European plates in a bright dining room.</p>"
        + deal.format("ChopeDeals: Save up to 30% at PORTA &gt;")
        + "<div></div><p>1 Unity Street, Singapore 237983 +65 6593 8855</p>"
        + "<h2>3. Bakalaki</h2><p>A Greek taverna.</p>"
        + deal.format("Chope: Save 20% at Bakalaki")
        + "<h3>Make a reservation at Bakalaki outlets</h3><p>38A Martin Road, Singapore 239072</p></article>"
    )
    entries = extract_listicle_entries(soup)
    assert [(e.name, e.postal_code) for e in entries] == [
        ("Porta", "237983"),
        ("Bakalaki", "239072"),
    ]
    assert entries[0].phone == "+65 6593 8855" and entries[0].links == []


@pytest.mark.parametrize(
    ("heading", "name"),
    [  # all live headings, 2027-01-01
        ("Cafe Kreams – Korean cafe with a canopy of autumn-coloured leaves", "Cafe Kreams"),
        ("Summerhill — private dome dining", "Summerhill"),
        ("JiangHu Hotpot – claw machine with over 130 titles", "JiangHu Hotpot"),
        ("Gibson: For craft cocktail connoisseurs", "Gibson"),
        ("Mama Shelter Singapore: $30++ per person high tea", "Mama Shelter Singapore"),
        ("Milano Pizza & Wine – 400°C “Sicilian Grandma Pizza”", "Milano Pizza & Wine"),
        ("Hey Kee review: Details at a glance", "Hey Kee"),
        ("Mo Bar presents its fourth volume", "Mo Bar"),
        ("SweeT.Rex – 1", "SweeT.Rex"),  # saved when "1-for-1 ..." was cut at its own hyphen
        # a tail written like a name is part of the name
        ("W Singapore – Sentosa Cove", None),
        ("Qi – House Of Sichuan", None),
        ("Nox – Dine in the Dark", None),
        ("The DEN - Kway Teow Kia & Bar", None),
        ("The Chow Kit – an Ormond Hotel", None),
        ("Aliff Tee – Ann Chin Popiah", None),
        ("Glow Festival (5 – 13 Jul)", None),
        ("Ya-Ge", None),
        ("2am: dessert bar", None),
        ("5 ON 25 – Dim sum with a view", "5 ON 25"),
        # still recognised as a link label, so it is retired and not listed as "Chope"
        ("Chope: Save 20% at Genius Central", None),
    ],
)
def test_a_tagline_is_not_part_of_the_name(heading: str, name: str | None) -> None:
    assert strip_news_wording(heading) == (name or heading)


def test_a_hyphen_inside_a_word_does_not_cut_the_heading() -> None:
    assert clean_venue_heading("3. Hole-in-the-Wall Cafe") == "Hole-in-the-Wall Cafe"
    heading = clean_venue_heading("3. Lee Do Restaurant – 1-for-1 lunch sets")
    assert heading == "Lee Do Restaurant – 1-for-1 lunch sets"  # kept whole as an alias
    assert strip_news_wording(heading) == "Lee Do Restaurant"
