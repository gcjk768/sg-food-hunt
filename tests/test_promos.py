"""Promotions: only sourced, current deals for the venues asked about; one message; occasion lines."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from sgfoodhunt.config import AppConfig, load_config
from sgfoodhunt.http.cache import read_json, write_json
from sgfoodhunt.occasion import CATEGORY, occasion_message
from sgfoodhunt.promos import (
    BATCH,
    PROMOS_FILE,
    STATE_FILE,
    due,
    find_promos,
    promo_line,
    promo_message,
    send_promos,
)
from sgfoodhunt.recheck import CLOSED_FILE, run_recheck
from sgfoodhunt.storage.runs import RunStore
from tests.test_stage5 import _scores, _venue, _write_run

CONFIG = Path(__file__).resolve().parents[1] / "config"
TODAY = date(2026, 10, 4)


class FakeAi:
    """Stands in for AiClient: records calls, answers with a canned reply."""

    def __init__(self, promos: list[dict[str, Any]], enabled: bool = True) -> None:
        self.promos, self.enabled = promos, enabled
        self.calls: list[Any] = []

    def task_enabled(self, task: str) -> bool:
        return self.enabled

    def ask(self, task: str, system: str, prompt: str, schema: dict[str, Any], **kw: Any) -> Any:
        self.calls.append((prompt, kw))
        return {"promos": self.promos}


def p(name: str, **kw: Any) -> dict[str, Any]:
    return {
        "name": name,
        "deal": "1-for-1 buffet, S$88++ for two",
        "ends": "2026-10-31",
        "url": "https://example.sg/deal",
        **kw,
    }


def test_only_sourced_current_deals_for_asked_venues() -> None:
    ai = FakeAi(
        [
            p("Lime"),
            p("Stranger"),  # not asked about
            p("Odette", url="http://insecure.sg/x"),  # not https
            p("Zen", ends="2026-09-01"),  # already ended
            p("Burnt Ends", ends=None, deal="Christmas festive buffet early bird"),
        ]
    )
    out = find_promos(ai, ["Lime", "Odette", "Zen", "Burnt Ends"], TODAY)  # type: ignore[arg-type]
    assert set(out) == {"Lime", "Burnt Ends"}
    assert out["Lime"]["festive"] is False and out["Burnt Ends"]["festive"] is True
    assert ai.calls[0][1] == {"web": True, "ttl_days": 1}


def test_a_deal_line_is_cut_short() -> None:
    ai = FakeAi([p("Lime", deal="1-for-1 " + "x" * 400)])
    out = find_promos(ai, ["Lime"], TODAY)  # type: ignore[arg-type]
    assert len(out["Lime"]["deal"]) == 150 and out["Lime"]["deal"].startswith("1-for-1 ")


def test_batches_and_off_switch() -> None:
    names = [f"Place {i}" for i in range(BATCH + 3)]
    ai = FakeAi([])
    find_promos(ai, names, TODAY)  # type: ignore[arg-type]
    assert len(ai.calls) == 2
    off = FakeAi([p("Lime")], enabled=False)
    assert find_promos(off, ["Lime"], TODAY) == {} and off.calls == []  # type: ignore[arg-type]
    assert find_promos(None, ["Lime"], TODAY) == {}


def test_message_and_lines_are_escaped_and_single() -> None:
    assert promo_message({}) is None
    promos = {"Tom & Jerry": {**p("Tom & Jerry", deal="<b>50% off</b>"), "festive": True}}
    text = promo_message(promos)
    assert text is not None and "&lt;b&gt;50% off" in text and "🎄" in text
    assert promo_line({**p("X"), "festive": False}).startswith("🎁 1-for-1 buffet")
    assert "until 2026-10-31" in promo_line({**p("X"), "festive": False})
    many = {f"Place {i}": {**p(f"Place {i}"), "festive": False} for i in range(200)}
    assert len(promo_message(many) or "") <= 3900


def test_occasion_list_gets_the_promo_line(tmp_path: Path) -> None:
    config = load_config(CONFIG)
    d = tmp_path / "runs" / "r1"
    d.mkdir(parents=True)
    venues = [{"id": "a", "name": "Lime", "cuisine": ["Buffet"], "price_level": 3}]
    (d / "scores.json").write_text(
        json.dumps({CATEGORY: [{"venue_id": "a", "rank": 1, "name": "Lime"}]}), encoding="utf-8"
    )
    (d / "venues.json").write_text(json.dumps(venues), encoding="utf-8")
    promos = {"Lime": {**p("Lime"), "festive": False}}
    text = occasion_message(config, RunStore(tmp_path), "r1", promos=promos)
    assert text is not None and "🎁 1-for-1 buffet" in text
    assert "🎁" not in (occasion_message(config, RunStore(tmp_path), "r1") or "")


class SilentAi(FakeAi):
    """Every call comes back empty-handed (API key capped, CLI down)."""

    def ask(self, *a: Any, **kw: Any) -> Any:
        self.calls.append((a, kw))
        return None


class ClosedAi(FakeAi):
    def ask(self, *a: Any, **kw: Any) -> Any:
        self.calls.append((a, kw))
        return {"closed": self.promos}


def test_a_search_with_no_answer_keeps_the_last_promos(
    app_config: AppConfig, run_store: RunStore
) -> None:
    _write_run(run_store, "20260908T000000Z", [_venue("v1", "Alpha")], _scores([("v1", "Alpha")]))
    data_dir = app_config.resolve(app_config.settings.paths.data_dir)
    old = {"found_at": "2026-09-01T00:00:00+00:00", "promos": {"Alpha": p("Alpha")}}
    write_json(data_dir / PROMOS_FILE, old)
    out = send_promos(app_config, run_store, SilentAi([]))  # type: ignore[arg-type]
    assert "no answer" in out
    assert read_json(data_dir / PROMOS_FILE) == old  # not wiped
    assert not (data_dir / STATE_FILE).exists() and due(app_config)  # the next run tries again
    # an answer, even an empty one, is saved and closes the week
    out = send_promos(app_config, run_store, FakeAi([]))  # type: ignore[arg-type]
    assert out == "saved 0 promos for the website" and not due(app_config)
    assert read_json(data_dir / PROMOS_FILE)["promos"] == {}


def test_recheck_is_weekly_and_counts_only_answers(
    app_config: AppConfig, run_store: RunStore
) -> None:
    venues = [_venue("v1", "Alpha"), _venue("v2", "Gone Cafe")]
    _write_run(
        run_store, "20260908T000000Z", venues, _scores([("v1", "Alpha"), ("v2", "Gone Cafe")])
    )
    path = app_config.resolve(app_config.settings.paths.data_dir) / CLOSED_FILE
    out = run_recheck(app_config, run_store, SilentAi([]))  # type: ignore[arg-type]
    assert out.startswith("checked 0 of 2")  # no answer is not a check
    assert not read_json(path).get("last_pass")  # and does not use up the week
    ai = ClosedAi([{"name": "Gone Cafe", "note": "closed in 2026", "url": "https://x.test/a"}])
    out = run_recheck(app_config, run_store, ai)  # type: ignore[arg-type]
    assert out == "checked 2 of 2, 1 closed (1 in all)"
    assert run_recheck(app_config, run_store, ai) == "not due yet"  # type: ignore[arg-type]
    assert len(ai.calls) == 1 and list(read_json(path)["closed"]) == ["Gone Cafe"]


def test_recheck_dates_follow_a_cleaned_name(tmp_path: Path) -> None:
    from sgfoodhunt.http.cache import write_json
    from sgfoodhunt.recheck import _state

    write_json(tmp_path / "c.json", {"checked": {"Kreams – cosy cafe": "2026-12-01"}})
    assert _state(tmp_path / "c.json")["checked"] == {"Kreams": "2026-12-01"}
