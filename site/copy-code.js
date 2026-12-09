(() => {
  function codeText(card) {
    return Array.from(card.querySelectorAll(".sql-code"))
      .map((line) => line.textContent || "")
      .join("\n");
  }

  async function copyToClipboard(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.select();
    document.execCommand("copy");
    textarea.remove();
  }

  document.querySelectorAll("[data-copy-code]").forEach((button) => {
    button.addEventListener("click", async () => {
      const card = button.closest(".sql-card");
      if (!card) return;
      const original = button.textContent || "Copy";
      try {
        await copyToClipboard(codeText(card));
        button.textContent = "Copied";
        button.setAttribute("aria-label", "Copied SQL");
      } catch (_error) {
        button.textContent = "Copy failed";
      }
      window.setTimeout(() => {
        button.textContent = original;
        button.setAttribute("aria-label", "Copy SQL");
      }, 1600);
    });
  });
})();
