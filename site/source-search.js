(() => {
  const input = document.querySelector("[data-source-search-input]");
  const sortSelect = document.querySelector("[data-source-sort-select]");
  const count = document.querySelector("[data-source-search-count]");
  const empty = document.querySelector("[data-source-search-empty]");
  const grid = document.querySelector("[data-source-grid]");
  const cards = Array.from(document.querySelectorAll("[data-source-card]"));

  if (!input || !count || cards.length === 0) return;

  // The server renders newest-first; remember that order so "Newest" is a stable reset.
  const initialIndex = new Map(cards.map((card, index) => [card, index]));

  function terms(value) {
    return value
      .trim()
      .toLocaleLowerCase()
      .split(/\s+/)
      .filter(Boolean);
  }

  function added(card) {
    return card.getAttribute("data-source-added") || "";
  }

  function sourceId(card) {
    return card.getAttribute("data-source-id") || "";
  }

  function tableCount(card) {
    return Number(card.getAttribute("data-source-tables") || "0");
  }

  const comparators = {
    newest: (a, b) => initialIndex.get(a) - initialIndex.get(b),
    oldest: (a, b) => {
      const undatedLast = Number(!added(a)) - Number(!added(b));
      return undatedLast || added(a).localeCompare(added(b)) || sourceId(a).localeCompare(sourceId(b));
    },
    name: (a, b) => sourceId(a).localeCompare(sourceId(b)),
    tables: (a, b) => tableCount(b) - tableCount(a) || sourceId(a).localeCompare(sourceId(b)),
  };

  function sort() {
    if (!grid || !sortSelect) return;
    const compare = comparators[sortSelect.value] || comparators.newest;
    cards
      .slice()
      .sort(compare)
      .forEach((card) => grid.appendChild(card));
  }

  function filter() {
    const queryTerms = terms(input.value || "");
    let visible = 0;

    cards.forEach((card) => {
      const haystack = (card.getAttribute("data-source-search-text") || "").toLocaleLowerCase();
      const matches = queryTerms.every((term) => haystack.includes(term));
      card.hidden = !matches;
      if (matches) visible += 1;
    });

    count.textContent = `Showing ${visible} of ${cards.length} sources`;
    if (empty) empty.hidden = visible !== 0;
  }

  input.addEventListener("input", filter);
  if (sortSelect) sortSelect.addEventListener("change", sort);
  sort();
  filter();
})();
