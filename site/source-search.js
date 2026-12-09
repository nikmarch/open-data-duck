(() => {
  const input = document.querySelector("[data-source-search-input]");
  const count = document.querySelector("[data-source-search-count]");
  const empty = document.querySelector("[data-source-search-empty]");
  const cards = Array.from(document.querySelectorAll("[data-source-card]"));

  if (!input || !count || cards.length === 0) return;

  function terms(value) {
    return value
      .trim()
      .toLocaleLowerCase()
      .split(/\s+/)
      .filter(Boolean);
  }

  function update() {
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

  input.addEventListener("input", update);
  update();
})();
