// Add-on interface pieces (see narratarr/mobilefix.py):
// - A "Release picking" section under Settings → Search & sources (narratarr/forkprefs.py),
//   saved on its own (to /api/settings/fork) the moment something changes, separate from
//   Narratarr's form.
// - A "Most seeders" choice in Discover's Sort menu.
(() => {
  const ID = "fork-prefs";
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  const html = (s) => `
    <div class="ph"><h3>Release picking</h3><p class="desc">How Narratarr chooses between releases for your Wanted books, in automatic searches and when you press Search now.</p></div>
    <div class="body">
      <div class="set-row">
        <label class="switch"><input type="checkbox" data-fork="prefer_seeders" ${s.prefer_seeders ? "checked" : ""}><i></i><span><b>Most seeders wins</b><small>Among releases that clearly match the book, take the one with the most seeders. Off: Narratarr's usual order (exact title, free LibriVox, M4B, then seeders).</small></span></label>
      </div>
      <div class="set-row">
        <label for="fork-words"><b>Preferred versions</b><small>Releases with any of these words win whenever one matches. Separate words with commas; leave empty for none.</small></label>
        <input class="input" id="fork-words" data-fork="preferred_words" value="${esc(s.preferred_words)}" placeholder="e.g. Full Cast" style="max-width:280px" />
      </div>
      <div class="set-row">
        <label class="switch"><input type="checkbox" data-fork="all_parts" ${s.all_parts ? "checked" : ""}><i></i><span><b>Grab every part</b><small>When the release is one part of several ("Part 1 of 3"), grab the other parts too. Each part becomes its own book.</small></span></label>
      </div>
      <p class="hint" data-fork-status aria-live="polite"></p>
    </div>`;

  async function call(method, body) {
    const r = await fetch("/api/settings/fork", {
      method, credentials: "same-origin",
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!r.ok) throw new Error(r.status === 403 ? "Only an admin can change this." : `Couldn't save (${r.status}).`);
    return r.json();
  }

  async function mount(anchor) {
    if (document.getElementById(ID)) return;
    const panel = document.createElement("section");
    panel.className = "panel";
    panel.id = ID;
    panel.dataset.page = anchor.dataset.page;
    panel.hidden = anchor.hidden;
    anchor.after(panel);
    let s;
    try { s = await call("GET"); } catch { panel.remove(); return; } // not an admin, or not available
    panel.innerHTML = html(s);
    const status = panel.querySelector("[data-fork-status]");
    let timer;
    const save = async () => {
      const body = {};
      panel.querySelectorAll("[data-fork]").forEach((el) => { body[el.dataset.fork] = el.type === "checkbox" ? el.checked : el.value; });
      try { await call("PUT", body); status.textContent = "Saved."; } catch (e) { status.textContent = e.message; }
    };
    // Keep these out of Narratarr's own settings form (its unsaved-changes bar and Save button).
    for (const type of ["input", "change"]) {
      panel.addEventListener(type, (e) => {
        e.stopPropagation();
        if (!e.target.dataset.fork) return;
        clearTimeout(timer);
        timer = setTimeout(save, e.target.type === "checkbox" ? 0 : 600);
      });
    }
  }

  // ---- "Most seeders" in Discover's Sort menu --------------------------------------------------
  // Discover sorts in the browser and has no seeders option, so this adds one and re-orders the
  // result cards by the seeder count each card shows. Cards without seeders (catalog and Usenet
  // results) go last. The choice is remembered until another sort is picked.
  const SORT_KEY = "fork.discoverSort";
  const SEEDS = /(\d[\d,]*)\s+seeders?\b/i;
  const seedsOf = (card) => {
    const m = SEEDS.exec(card.querySelector(".facts, .meta")?.textContent || card.textContent || "");
    return m ? parseInt(m[1].replace(/,/g, ""), 10) : -1;
  };
  const wantSeeders = () => { try { return localStorage.getItem(SORT_KEY) === "seeders"; } catch { return false; } };
  const setSeeders = (on) => { try { on ? localStorage.setItem(SORT_KEY, "seeders") : localStorage.removeItem(SORT_KEY); } catch { /* fine */ } };

  function sortMenu() {
    const sel = document.querySelector('#view #refine select[data-r="sort"]');
    const grid = document.querySelector("#view #grid");
    if (!sel || !grid) return;
    const hasSeeds = [...grid.querySelectorAll(":scope > article.card")].some((c) => seedsOf(c) >= 0);
    let opt = sel.querySelector('option[value="seeders"]');
    if (!opt && hasSeeds) {
      opt = new Option("Most seeders", "seeders");
      sel.add(opt, 1);
    }
    if (!opt) return;
    if (wantSeeders() && sel.value !== "seeders") sel.value = "seeders";
    if (!sel.dataset.forkSort) {
      sel.dataset.forkSort = "1";
      sel.addEventListener("change", () => setSeeders(sel.value === "seeders"), true);
    }
  }

  let sorting = false;
  function sortCards() {
    const grid = document.querySelector("#view #grid");
    if (!grid || !wantSeeders() || sorting) return;
    const cards = [...grid.querySelectorAll(":scope > article.card")];
    const sorted = cards.map((c, i) => [c, seedsOf(c), i]).sort((a, b) => b[1] - a[1] || a[2] - b[2]).map(([c]) => c);
    if (sorted.every((c, i) => c === cards[i])) return; // already in order
    sorting = true;
    const after = cards[cards.length - 1]?.nextSibling || null; // keep anything after the cards (a "more" button) last
    for (const c of sorted) { c.classList.add("smooth-keep"); grid.insertBefore(c, after); }
    sorting = false;
  }

  const look = () => {
    sortMenu();
    sortCards();
    const anchor = [...document.querySelectorAll('#view section.panel[data-page="search"]')]
      .find((p) => /Wanted/.test(p.querySelector(".ph h3")?.textContent || ""));
    if (anchor) mount(anchor);
  };
  new MutationObserver(look).observe(document.documentElement, { childList: true, subtree: true });
  look();
})();
