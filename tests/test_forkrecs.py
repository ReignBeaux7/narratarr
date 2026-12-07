import pytest

from narratarr import audible, db, forkrecs, wanted
from narratarr.sources import audible as audible_source


def product(asin, title, author="A. Writer", language="english"):
    return {"asin": asin, "title": title, "authors": [{"name": author}], "narrators": [{"name": "N. Reader"}],
            "product_images": {"500": f"https://img.example/{asin}._SL500_.jpg"}, "language": language,
            "content_delivery_type": "SinglePartBook", "runtime_length_min": 600, "release_date": "2024-01-01"}


CATALOG = {
    "OWN1": product("OWN1", "Book One"), "OWN2": product("OWN2", "Book Two", "B. Author"),
    "SIM1": product("SIM1", "Liked by Many"), "SIM2": product("SIM2", "Also Good", "C. Writer"),
    "NEXT": product("NEXT", "Book One Part Two"), "FOREIGN": product("FOREIGN", "Fremd", language="german"),
    "DUPE": product("DUPE", "Book Two", "B. Author"),  # another edition of a library book
}
SIMS = {
    ("OWN1", "RawSimilarities"): ["SIM1", "SIM2", "FOREIGN", "OWN2"],
    ("OWN2", "RawSimilarities"): ["SIM1", "DUPE"],
    ("OWN1", "NextInSameSeries"): ["NEXT"],
}


@pytest.fixture
def catalog(monkeypatch):
    calls = []

    async def fake_get(url, params=None, client=None):
        calls.append(url)
        if url.endswith("/sims"):
            asin = url.rsplit("/", 2)[-2]
            return {"similar_products": [{"asin": a} for a in SIMS.get((asin, params["similarity_type"]), [])]}
        if url.endswith("/products"):
            return {"products": [CATALOG[a] for a in params["asins"].split(",") if a in CATALOG]}
        return None

    monkeypatch.setattr(audible, "_get", fake_get)
    monkeypatch.setattr(audible, "region", lambda: "us")
    forkrecs._picks.update(key="", built=0.0, books=[])
    forkrecs._seeders.clear()
    return calls


def library():
    db.insert({"source": "audible", "source_url": "audible:OWN1", "asin": "OWN1", "title": "Book One", "author": "A. Writer",
               "status": "completed", "kind": "audiobook"})
    db.insert({"source": "audible", "source_url": "audible:OWN2", "asin": "OWN2", "title": "Book Two", "author": "B. Author",
               "status": "completed", "kind": "audiobook"})


@pytest.mark.asyncio
async def test_picks_skip_owned_foreign_and_other_editions(catalog):
    library()
    books = await forkrecs.picks()
    asins = [b["asin"] for b in books]
    assert set(asins) == {"SIM1", "SIM2", "NEXT"}
    assert asins[0] in ("NEXT", "SIM1")  # next in series and books liked by several seeds rank highest
    assert asins.index("SIM1") < asins.index("SIM2")


@pytest.mark.asyncio
async def test_empty_library_gives_no_picks(catalog):
    assert await forkrecs.picks() == []


@pytest.mark.asyncio
async def test_catalog_errors_dont_break_the_page(monkeypatch):
    library()

    async def broken(*a, **k):
        raise audible.AudibleError("down")

    monkeypatch.setattr(audible, "_get", broken)
    forkrecs._picks.update(key="", built=0.0, books=[])
    p = await forkrecs.page(1)
    assert p.items == []


def test_best_seeders_only_counts_real_matches():
    found = [
        {"usable": True, "language_ok": True, "match": 99, "source": "prowlarr", "seeders": 40},
        {"usable": True, "language_ok": True, "match": 99, "source": "prowlarr", "seeders": 120},
        {"usable": True, "language_ok": True, "match": 50, "source": "prowlarr", "seeders": 900},  # a different book
        {"usable": False, "language_ok": True, "match": 99, "source": "prowlarr", "seeders": 800},  # no client for it
        {"usable": True, "language_ok": True, "match": 99, "source": "librivox", "seeders": None},
    ]
    assert forkrecs.best_seeders(found) == 120
    assert forkrecs.best_seeders([]) is None


@pytest.mark.asyncio
async def test_page_shows_seeders_and_puts_available_first(catalog, monkeypatch):
    library()

    async def fake_find(book):
        if book["asin"] == "SIM2":
            return [{"usable": True, "language_ok": True, "match": wanted.AUTO_MATCH, "source": "prowlarr", "seeders": 33}]
        return []

    monkeypatch.setattr(wanted, "find_releases", fake_find)
    p = await forkrecs.page(1)
    first = p.items[0].to_dict()
    assert first["title"] == "Also Good" and first["seeders"] == 33
    assert all(i.seeders is None for i in p.items[1:])
    assert (await forkrecs.page(2)).items == []


@pytest.mark.asyncio
async def test_audible_tab_gets_the_category(catalog, monkeypatch):
    library()
    forkrecs.install()

    async def nothing(book):
        return []

    monkeypatch.setattr(wanted, "find_releases", nothing)
    src = audible_source.AudibleCatalog()
    slugs = [c.slug for c in src.categories()]
    assert slugs[1] == forkrecs.CATEGORY
    p = await src.latest(1, forkrecs.CATEGORY)
    assert {i.title for i in p.items} == {"Liked by Many", "Also Good", "Book One Part Two"}
