"""Stage two driver: raw sightings of a run -> venues -> per category scores -> vault notes and exports.

Runs entirely offline from the run's stored JSONL, so ``sgfh rank`` can re-score after a weight
change without touching any source.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sgfoodhunt.ai import AiClient, build_ai_client, estimate_prices
from sgfoodhunt.config import AppConfig
from sgfoodhunt.dedup import Venue, build_venues
from sgfoodhunt.dedup.registry import MatchStats
from sgfoodhunt.diff import RunDiff, compute_diff
from sgfoodhunt.enrich import EnrichStats, OneMapGeocoder, enrich_venues
from sgfoodhunt.enrich.geocode import onemap_token
from sgfoodhunt.http.cache import ResponseCache, write_json
from sgfoodhunt.http.client import AsyncApiClient
from sgfoodhunt.reporting.exports import export_category_csvs, export_merged_json
from sgfoodhunt.reporting.memory import (
    MEMORY_CAP,
    log_activity,
    recent_activity,
    venue_memory,
)
from sgfoodhunt.reporting.venue_notes import (
    move_renamed_notes,
    read_personal_notes,
    venue_note_name,
    write_category_notes,
    write_venue_notes,
)
from sgfoodhunt.reviews import analyse_venue
from sgfoodhunt.reviews.analysis import record_rating_history
from sgfoodhunt.scoring import ScoredVenue, score_category
from sgfoodhunt.social import SocialStats, run_social
from sgfoodhunt.storage.runs import RunStore
from sgfoodhunt.storage.vault import VENUES, Vault

log = logging.getLogger(__name__)

# Unpriced venues sent to the model per run (10 a call). The local model needs about a minute
# or more per call (2-3 on the NAS), so a backlog clears over several runs, not in one long one.
PRICE_ESTIMATES_PER_RUN = 200


@dataclass(slots=True)
class RankResult:
    run_id: str
    venues: dict[str, Venue]
    scores: dict[str, list[ScoredVenue]]
    match_stats: MatchStats
    enrich_stats: EnrichStats = field(default_factory=EnrichStats)
    social_stats: SocialStats = field(default_factory=SocialStats)
    diff: RunDiff | None = None
    sheets: list[str] = field(default_factory=list)
    personal_count: int = 0
    notes_written: int = 0
    exports: dict[str, str] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {
            "venues_total": len(self.venues),
            "venues_new": self.match_stats.created,
            "sightings": self.match_stats.sightings,
            "fuzzy_merges": len(self.match_stats.merges),
            "geocoded": self.enrich_stats.geocoded,
            "mrt_assigned": self.enrich_stats.mrt_assigned,
            "social": self.social_stats.as_dict(),
            "personal_notes": self.personal_count,
            "venue_notes_written": self.notes_written,
            "ranked_per_category": {
                k: sum(1 for s in v if not s.excluded_reason and not s.hidden)
                for k, v in self.scores.items()
            },
        }


def default_geocoder(
    config: AppConfig, cache: ResponseCache, dry_run: bool = False
) -> OneMapGeocoder:
    client = AsyncApiClient(
        config.settings.http,
        cache,
        rpm=config.settings.api_rate_limits.get("onemap", 60),
        dry_run=dry_run,
    )
    token = (
        None
        if dry_run
        else onemap_token(config.secrets, config.resolve(config.settings.paths.data_dir))
    )
    return OneMapGeocoder(client, token=token)


def _memory(
    vault: Vault, config: AppConfig, venue: Venue, ranks: dict[str, int], activity: list[str]
) -> str:
    """Vault memory for a venue now in a top list; "" otherwise, so quiet venues keep their
    cached AI answer (the prompt only changes when the venue's ranks or log change)."""
    top_n = config.settings.scoring.top_n
    labels = {c.key: c.display_name for c in config.categories.categories}

    def tops(rs: object) -> str:
        if not isinstance(rs, dict):
            return ""
        return "; ".join(
            f"#{r} · {labels[k]}"
            for k, r in sorted(rs.items(), key=lambda kv: kv[1])
            if isinstance(r, int) and r <= top_n and k in labels
        )

    now = tops(ranks)
    if not now:
        return ""
    name = venue_note_name(venue)
    try:  # the note still holds last run's ranks (it is rewritten after this)
        note = vault.read(VENUES, name)
        before = tops(note.frontmatter.get("ranks")) if note else ""
    except Exception:
        before = ""
    head = f"Now: {now}\nLast run: {before or 'not in a top list'}"
    past = venue_memory(vault, name, activity, MEMORY_CAP - len(head) - 1)
    return f"{head}\n{past}" if past else head


async def rank_run(
    config: AppConfig,
    store: RunStore,
    vault: Vault,
    run_id: str,
    hide_visited: bool = False,
    category_keys: list[str] | None = None,
    geocoder: OneMapGeocoder | None = None,
    cache: ResponseCache | None = None,
    social_offline: bool = False,
    social_exports_only: bool = False,
    ai: AiClient | None = None,
) -> RankResult:
    """Dedup -> enrich -> analyse reviews -> score -> notes and exports for a stored run.

    ``geocoder`` may be None to skip OneMap lookups (venues keep whatever coordinates a source
    gave them; nearest MRT is still computed for those).
    """
    run_dir = store.run_dir(run_id)
    rows = list(store.iter_candidates(run_id))
    registry, match_stats = build_venues(config, rows, run_id, run_dir)
    venues = dict(registry.venues)
    seen = [v for v in venues.values() if v.last_seen_run == run_id]
    for v in seen:
        record_rating_history(v, run_id)
    enrich_stats = await enrich_venues(seen, geocoder)
    cache = cache or ResponseCache(config.resolve(config.settings.paths.cache_dir))
    if ai is None:
        ai = build_ai_client(config.settings.ai, cache, offline=social_offline)
    # price tiers (website only) hide a venue with no price: ask the model for the unpriced ones
    # in those tiers' pools, newest first. A stated price always wins over the estimate. Runs
    # before review analysis: both share the call cap, and a big batch of new venues used it all.
    tier_pools = {
        k
        for c in config.categories.categories
        if c.hard_filters.price_levels
        for k in (c.key, *c.pool_from)
    }
    unpriced = sorted(
        (
            v
            for v in venues.values()
            if v.price_level is None
            and v.price_estimate is None
            and tier_pools.intersection(v.category_keys)
        ),
        key=lambda v: v.last_seen_run or "",
        reverse=True,
    )
    prices_estimated = (
        estimate_prices(ai, unpriced, PRICE_ESTIMATES_PER_RUN) if ai is not None else 0
    )
    for v in venues.values():
        analyse_venue(v, config, ai=ai if v.last_seen_run == run_id else None)
    social_stats = SocialStats(enabled=False)
    if config.settings.social.enabled:
        social_cache = cache or ResponseCache(config.resolve(config.settings.paths.cache_dir))
        social_stats = await run_social(
            config,
            social_cache,
            venues,
            run_id,
            offline=social_offline,
            exports_only=social_exports_only,
        )
    buzz = {
        vid: b.score * config.settings.scoring.buzz_bonus_max
        for vid, b in social_stats.buzz.items()
    }
    vault.ensure()
    if moved := move_renamed_notes(vault, venues):
        log.info("vault: %d notes moved to a venue's new name", moved)
    if prices_estimated:
        left = len(unpriced) - prices_estimated
        log.info("price tiers estimated for %d venues (%d left)", prices_estimated, left)
        log_activity(
            vault, "💰", f"{prices_estimated} price tiers estimated", f"{left} still unpriced"
        )
    personal = read_personal_notes(vault, list(venues.values()))

    wanted = category_keys or [c.key for c in config.categories.categories]
    scores: dict[str, list[ScoredVenue]] = {}
    aspects = {v.id: v.aspects for v in venues.values() if v.aspects}
    trends = {v.id: v.rating_trend or "unknown" for v in venues.values()}
    for key in wanted:
        cat = config.categories.get(key)
        sources = {key, *cat.pool_from}
        pool = [v for v in venues.values() if sources.intersection(v.category_keys)]
        if not pool:
            continue
        scores[key] = score_category(
            cat,
            pool,
            config.settings.scoring,
            personal=personal,
            aspects=aspects,
            trends=trends,
            buzz=buzz,
            hide_visited=hide_visited,
        )
    ranks: dict[str, dict[str, int]] = {}
    tiers = {c.key for c in config.categories.categories if c.pool_from}
    for key, scored in scores.items():
        if key in tiers:
            continue  # website-only lists: keep AI prompts (and their cache) and best_for unchanged
        for sv in scored:
            if sv.rank:
                ranks.setdefault(sv.venue_id, {})[key] = sv.rank
    # 30 days, filtered per venue: a venue's lines only change when something happens to it,
    # so its prompt (and the 90-day AI cache key) stays stable on quiet days
    activity = recent_activity(vault, days=30) if ai is not None else []
    for v in venues.values():
        live = ai is not None and v.last_seen_run == run_id
        memory = _memory(vault, config, v, ranks.get(v.id, {}), activity) if live else ""
        analyse_venue(v, config, ranks.get(v.id), ai=ai if live else None, memory=memory)
    registry.save()
    write_json(run_dir / "venues.json", [v.to_dict() for v in seen])
    write_json(
        run_dir / "scores.json",
        {k: [s.to_dict() for s in v] for k, v in scores.items()},
    )
    notes_written = write_venue_notes(vault, config, list(venues.values()), scores, run_id)
    write_category_notes(vault, config, scores, venues, run_id)
    exports_dir = config.resolve(config.settings.paths.exports_dir) / run_id
    csvs = export_category_csvs(config, scores, venues, exports_dir)
    merged = export_merged_json(config, scores, venues, exports_dir, run_id)
    diff = compute_diff(config, store, run_id)
    if diff.new_venues:
        shown = [
            f"[[{vault.link_target(VENUES, venue_note_name(venues[e['venue_id']]))}|{e['name']}]]"
            for e in diff.new_venues[:10]
            if e["venue_id"] in venues
        ]
        more = f" +{len(diff.new_venues) - 10} more" if len(diff.new_venues) > 10 else ""
        log_activity(
            vault, "🔎", f"{len(diff.new_venues)} new venues found", ", ".join(shown) + more
        )
    sheets: list[str] = []
    if config.settings.exports.google_sheets:
        from sgfoodhunt.sheets import export_csvs_to_sheets

        try:
            sheets = export_csvs_to_sheets(csvs)
        except Exception as exc:
            log.warning("google sheets export skipped: %s", exc)
    result = RankResult(
        run_id=run_id,
        venues=venues,
        scores=scores,
        match_stats=match_stats,
        enrich_stats=enrich_stats,
        social_stats=social_stats,
        diff=diff,
        sheets=sheets,
        personal_count=len(personal),
        notes_written=notes_written,
        exports={**{k: str(p) for k, p in csvs.items()}, "merged_json": str(merged)},
    )
    record = store.load_run(run_id)
    record.stats["ranking"] = result.summary()
    if ai is not None:
        record.stats["ai"] = ai.stats.as_dict()
    record.stats["diff"] = {
        "prev_run_id": diff.prev_run_id,
        "empty": diff.is_empty,
        "new_venues": len(diff.new_venues),
    }
    store.save_run(record)
    log.info(
        "ranked %d categories over %d venues (%d new); %d venue notes written",
        len(scores),
        len(venues),
        match_stats.created,
        notes_written,
    )
    return result
