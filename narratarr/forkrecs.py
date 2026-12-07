"""Books you might like, checked against your own indexers (part of the add-on fix; see mobilefix.py).

Adds a "Picked for you" category to Discover's Audible tab. It looks at the audiobooks in the
library (the ones you've listened to first, then the newest), asks Audible's catalog for
"listeners also enjoyed" and "next in the same series" for each, and leaves out anything
already in the library. Each pick is then searched for on your indexers, so the cards show how
many seeders it has; the ones you can get come first. Picking one opens Narratarr's usual book
page, where Want grabs it the normal way.

The list is rebuilt when the library changes or after 12 hours. Indexer checks run in the
background a few at a time and are remembered for 12 hours, so the first visit may show some
picks without seeders yet; they fill in on the next visit.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time

import httpx

from . import audible, db, wanted
from .sources.base import Category, Page

log = logging.getLogger("narratarr.forkrecs")

CATEGORY = "fork-picked-for-you"
NAME = "Picked for you"
SEEDS = 15          # library books the picks are based on
PER_SEED = 12       # "also enjoyed" books asked for per library book
KEEP = 60           # picks shown
CHECK = 30          # picks searched for on the indexers
AT_ONCE = 3         # indexer searches running at the same time
FIRST_WAIT = 8      # seconds the first visit waits for indexer checks before showing the list
LIST_TTL = 12 * 3600
FOUND_TTL, MISSING_TTL = 12 * 3600, 6 * 3600

_picks: dict = {"key": "", "built": 0.0, "books": []}
_seeders: dict[str, tuple[float, int | None]] = {}  # asin -> (checked at, best seeders or None)
_build_lock = asyncio.Lock()
_checker: asyncio.Task | None = None


# ---- picking ----------------------------------------------------------------------------------

def seeds(books: list[dict]) -> list[dict]:
    """Library audiobooks Audible knows, listened-to first, then the newest."""
    mine = [b for b in books if b.get("asin") and wanted.kind_of(b) == "audiobook"]

    def weight(b: dict) -> tuple:
        listened = bool(b.get("finished")) or (b.get("listen_position") or 0) > 600
        return (listened, b.get("listened_at") or 0, b.get("added_at") or 0)

    return sorted(mine, key=weight, reverse=True)[:SEEDS]


async def similar(asin: str, kind: str, client: httpx.AsyncClient | None = None) -> list[str]:
    """ASINs Audible relates to a book: RawSimilarities ("also enjoyed") or NextInSameSeries."""
    try:
        data = await audible._get(f"{audible.api_base()}/products/{asin}/sims",
                                  {"similarity_type": kind, "num_results": PER_SEED}, client)
    except audible.AudibleError:
        return []
    if not isinstance(data, dict):
        return []
    found = data.get("similar_products") or data.get("products") or []
    return [p["asin"] for p in found if isinstance(p, dict) and p.get("asin")]


def library_key(books: list[dict]) -> str:
    return hashlib.sha1(",".join(sorted(b.get("asin") or "" for b in books)).encode()).hexdigest()


async def build(books: list[dict]) -> list[dict]:
    """Audible books to suggest, best first, none already in the library."""
    picks_from = seeds(books)
    if not picks_from:
        return []
    votes: dict[str, float] = {}
    async with httpx.AsyncClient(timeout=audible.TIMEOUT) as client:
        jobs = [similar(b["asin"], kind, client) for b in picks_from for kind in ("RawSimilarities", "NextInSameSeries")]
        results = await asyncio.gather(*jobs, return_exceptions=True)
        for i, res in enumerate(results):
            if isinstance(res, BaseException):
                continue
            next_in_series = i % 2 == 1
            for rank, asin in enumerate(res):
                votes[asin] = votes.get(asin, 0.0) + (2.5 if next_in_series else 1.0 + 0.5 * (PER_SEED - rank) / PER_SEED)
        owned = {b.get("asin") for b in books if b.get("asin")}
        order = [a for a in sorted(votes, key=lambda a: votes[a], reverse=True) if a not in owned][: KEEP * 2]
        if not order:
            return []
        try:
            found = await audible.products(order, client)
        except audible.AudibleError:
            return []
    found = audible._keep(found, audible.region())
    found = [b for b in found if not wanted.in_library(b["asin"], b["title"], b["author"], books)]
    found.sort(key=lambda b: votes.get(b["asin"], 0.0), reverse=True)
    return found[:KEEP]


async def picks() -> list[dict]:
    books = db.list_books()
    key = library_key(books)
    async with _build_lock:
        if _picks["key"] != key or time.time() - _picks["built"] > LIST_TTL or not _picks["books"]:
            _picks.update(key=key, built=time.time(), books=await build(books))
    return list(_picks["books"])


# ---- checking the indexers --------------------------------------------------------------------

def best_seeders(found: list[dict]) -> int | None:
    """Most seeders among releases that clearly are this book and can be downloaded."""
    good = [i.get("seeders") or 0 for i in found
            if i.get("usable") and i.get("language_ok", True) and i.get("match", 0) >= wanted.AUTO_MATCH
            and i.get("source") in ("prowlarr", "torznab") and i.get("protocol") != "usenet" and (i.get("seeders") or 0) > 0]
    return max(good) if good else None


def known(asin: str) -> bool:
    hit = _seeders.get(asin)
    return bool(hit) and time.time() - hit[0] < (FOUND_TTL if hit[1] else MISSING_TTL)


async def check(books: list[dict]) -> None:
    todo = [b for b in books[:CHECK] if not known(b["asin"])]
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(b: dict) -> None:
        async with gate:
            try:
                found = await wanted.find_releases({"title": b["title"], "author": b["author"], "kind": "audiobook",
                                                    "asin": b["asin"], "narrators": b.get("narrators") or []})
                _seeders[b["asin"]] = (time.time(), best_seeders(found))
            except Exception:  # noqa: BLE001 - one search failing shouldn't stop the rest
                log.debug("Couldn't check %s on the indexers", b.get("title"), exc_info=True)

    await asyncio.gather(*(one(b) for b in todo))


def start_checking(books: list[dict]) -> asyncio.Task | None:
    global _checker
    if _checker is None or _checker.done():
        if any(not known(b["asin"]) for b in books[:CHECK]):
            _checker = asyncio.get_running_loop().create_task(check(books))
    return _checker


async def page(number: int = 1) -> Page:
    from .sources import audible as audible_source

    if number > 1:
        return Page(items=[], page=number, total_pages=1)
    books = await picks()
    task = start_checking(books)
    if task and not task.done():
        try:
            await asyncio.wait_for(asyncio.shield(task), FIRST_WAIT)
        except asyncio.TimeoutError:
            pass  # the rest fill in on the next visit
    items = []
    for b in books:
        d = audible_source.to_details(b)
        d.seeders = _seeders.get(b["asin"], (0, None))[1]
        items.append(d)
    items.sort(key=lambda d: d.seeders is None)  # the ones on your indexers first; otherwise best pick first
    return Page(items=items, page=1, total_pages=1)


# ---- wiring -----------------------------------------------------------------------------------

def install() -> None:
    """Add the category to the Audible tab of Discover."""
    from .sources import audible as audible_source

    cls = audible_source.AudibleCatalog
    if getattr(cls, "_fork_picks", False):
        return
    plain_categories, plain_latest = cls.categories, cls.latest

    def categories(self) -> list[Category]:
        cats = plain_categories(self)
        return cats[:1] + [Category(CATEGORY, NAME)] + cats[1:]

    async def latest(self, page_number: int = 1, category: str | None = None) -> Page:
        if category == CATEGORY:
            return await page(page_number)
        return await plain_latest(self, page_number, category)

    cls.categories, cls.latest, cls._fork_picks = categories, latest, True
