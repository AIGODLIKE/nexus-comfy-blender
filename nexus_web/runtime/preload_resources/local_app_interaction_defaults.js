(() => {
  const selectableSelector = [
    "textarea",
    "input:not([type])",
    "input[type='text']",
    "input[type='search']",
    "input[type='email']",
    "input[type='url']",
    "input[type='tel']",
    "input[type='password']",
    "input[type='number']",
    "[contenteditable]:not([contenteditable='false' i])",
    "[data-nexus-selectable]"
  ].join(",");

  const styleSheet = new CSSStyleSheet();
  styleSheet.replaceSync(`
    :where(html) {
      -webkit-user-select: none;
      user-select: none;
    }
    :where(
      textarea,
      input:not([type]),
      input[type="text"],
      input[type="search"],
      input[type="email"],
      input[type="url"],
      input[type="tel"],
      input[type="password"],
      input[type="number"],
      [contenteditable]:not([contenteditable="false" i]),
      [data-nexus-selectable],
      [data-nexus-selectable] *
    ) {
      -webkit-user-select: text;
      user-select: text;
    }
  `);
  const onPointerDown = (event) => {
    if (disposed) return;
    if (event.button !== 0 || event.isPrimary === false) return;
    const path = typeof event.composedPath === "function"
      ? event.composedPath()
      : [event.target];
    const isSelectable = path.some((node) =>
      node instanceof Element && node.matches(selectableSelector)
    );
    if (isSelectable) return;
    const selection = globalThis.getSelection?.();
    if (selection && !selection.isCollapsed) selection.removeAllRanges();
  };
  let listening = false;
  let adopted = false;
  let disposed = false;
  const dispose = () => {
    if (disposed) return;
    disposed = true;
    let failure;
    if (listening) {
      listening = false;
      try { document.removeEventListener("pointerdown", onPointerDown, true); }
      catch (error) { failure = {error}; }
    }
    if (adopted) {
      adopted = false;
      try { document.adoptedStyleSheets = document.adoptedStyleSheets.filter((sheet) => sheet !== styleSheet); }
      catch (error) { failure = failure || {error}; }
    }
    if (failure) throw failure.error;
  };
  try {
    adopted = true;
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styleSheet];
    listening = true;
    document.addEventListener("pointerdown", onPointerDown, true);
    return dispose;
  } catch (error) {
    try { dispose(); }
    finally { throw error; }
  }
});
