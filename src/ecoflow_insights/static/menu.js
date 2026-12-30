// Makes the menu beside the page small or wide again, and remembers it in this browser. This is not a module, so that it
// runs before the page is drawn: otherwise a small menu would be wide for a moment on every page.
{
  const root = document.documentElement;
  const isSmall = () => root.hasAttribute("data-small-menu");
  const restore = () => {
    try {
      root.toggleAttribute("data-small-menu", localStorage.getItem("menu") === "small");
    } catch {} // the browser may not allow storage, and then it is only not remembered
  };
  restore();

  addEventListener("DOMContentLoaded", () => {
    const button = document.getElementById("resize-menu");
    const links = document.querySelectorAll("nav a");
    const beside = matchMedia("(min-width: 1400px)"); // as in style.css
    const name = () => {
      button.dataset.tip = isSmall() ? "Expand menu" : "Collapse menu";
      button.setAttribute("aria-label", button.dataset.tip);
      for (const link of links) link.dataset.tip = isSmall() && beside.matches ? link.textContent.trim() : ""; // only its icon is left to see
    };
    button.addEventListener("click", () => {
      root.toggleAttribute("data-small-menu");
      name();
      try {
        localStorage.setItem("menu", isSmall() ? "small" : "wide");
      } catch {}
    });
    name();
    beside.addEventListener("change", name);
    // It can have changed on another page: in another tab, or before going back to this one
    const again = () => { restore(); name(); };
    addEventListener("storage", again);
    addEventListener("pageshow", (event) => { if (event.persisted) again(); });

    // The page that is already open would only load again, and flicker. With a key held down it opens elsewhere.
    document.querySelector("nav [aria-current]").addEventListener("click", (event) => {
      if (!event.metaKey && !event.ctrlKey && !event.shiftKey) event.preventDefault();
    });
  });
}
