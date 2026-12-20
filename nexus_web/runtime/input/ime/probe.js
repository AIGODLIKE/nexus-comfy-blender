(function () {
  var BRIDGE_PREFIX = "NEXUS_BRIDGE:";
  var oldTitle = document.title;

  function number(value, fallback) {
    return Number.isFinite(value) ? value : fallback;
  }

  function emit(rect) {
    if (!rect) {
      return;
    }
    var x = Math.round(number(rect.left, 0));
    var y = Math.round(number(rect.top, 0));
    var width = Math.max(1, Math.round(number(rect.width, 1)));
    var height = Math.max(1, Math.round(number(rect.height, 16)));
    document.title = BRIDGE_PREFIX + "ime_probe_rect," + x + "," + y + "," + width + "," + height;
    window.setTimeout(function () {
      if (document.title.indexOf(BRIDGE_PREFIX) === 0) {
        document.title = oldTitle;
      }
    }, 0);
  }

  function isTextControl(element) {
    if (!element) {
      return false;
    }
    if (element instanceof HTMLTextAreaElement) {
      return true;
    }
    if (!(element instanceof HTMLInputElement)) {
      return false;
    }
    return /^(email|number|password|search|tel|text|url)$/i.test(element.type || "text");
  }

  function caretLineHeight(style) {
    var parsedFontSize = parseFloat(style.fontSize);
    var normalHeight = Number.isFinite(parsedFontSize) && parsedFontSize > 0 ? parsedFontSize * 1.2 : 16;
    var parsedLineHeight = parseFloat(style.lineHeight);
    if (Number.isFinite(parsedLineHeight) && parsedLineHeight > 0) {
      return Math.min(parsedLineHeight, normalHeight);
    }
    return normalHeight;
  }

  function positiveNumber(value, fallback) {
    return Number.isFinite(value) && value > 0 ? value : fallback;
  }

  function unscaledElementWidth(element, bounds, style) {
    return positiveNumber(
      Number(element.offsetWidth || 0),
      positiveNumber(parseFloat(style.width), positiveNumber(bounds.width, 1))
    );
  }

  function unscaledElementHeight(element, bounds, style) {
    return positiveNumber(
      Number(element.offsetHeight || 0),
      positiveNumber(parseFloat(style.height), positiveNumber(bounds.height, 1))
    );
  }

  function textControlCaretRect(element) {
    var style = window.getComputedStyle(element);
    var bounds = element.getBoundingClientRect();
    var marker = document.createElement("span");
    var mirror = document.createElement("div");
    var selectionEnd = 0;
    try {
      selectionEnd = typeof element.selectionEnd === "number" ? element.selectionEnd : 0;
    } catch (_error) {
      selectionEnd = 0;
    }

    var isInput = element instanceof HTMLInputElement;
    mirror.style.position = "fixed";
    mirror.style.visibility = "hidden";
    mirror.style.pointerEvents = "none";
    mirror.style.left = "0px";
    mirror.style.top = "0px";
    mirror.style.overflow = "hidden";
    // Match the control's own wrap behaviour: textarea wraps, input stays single-line.
    mirror.style.whiteSpace = isInput ? "pre" : "pre-wrap";
    mirror.style.wordWrap = isInput ? "normal" : "break-word";
    // Copy every box + text metric that affects glyph advance and the line-break
    // column, so the mirror's per-glyph width and wrap point match the real
    // control. width/height are the computed (used) values paired with
    // box-sizing -- exact content box, unlike getBoundingClientRect. Dropping
    // any of word-spacing / tab-size / kerning / variant drifts CJK glyphs by
    // sub-pixels that accumulate into a whole-column error (early wrap + drift).
    [
      "direction",
      "boxSizing",
      "width",
      "height",
      "borderLeftWidth",
      "borderRightWidth",
      "borderTopWidth",
      "borderBottomWidth",
      "borderStyle",
      "paddingLeft",
      "paddingRight",
      "paddingTop",
      "paddingBottom",
      "fontFamily",
      "fontSize",
      "fontWeight",
      "fontStyle",
      "fontVariant",
      "fontStretch",
      "fontSizeAdjust",
      "fontFeatureSettings",
      "fontKerning",
      "lineHeight",
      "letterSpacing",
      "wordSpacing",
      "textAlign",
      "textIndent",
      "textTransform",
      "textDecoration",
      "tabSize",
      "MozTabSize",
    ].forEach(function (name) {
      var value = style[name];
      if (value !== undefined && value !== null && value !== "") {
        mirror.style[name] = value;
      }
    });

    mirror.textContent = String(element.value || "").slice(0, selectionEnd);
    marker.textContent = "\u200b";
    mirror.appendChild(marker);
    document.body.appendChild(mirror);
    var markerBounds = marker.getBoundingClientRect();
    var mirrorBounds = mirror.getBoundingClientRect();
    document.body.removeChild(mirror);
    var unscaledWidth = unscaledElementWidth(element, bounds, style);
    var unscaledHeight = unscaledElementHeight(element, bounds, style);
    var scaleX = positiveNumber(bounds.width / unscaledWidth, 1);
    var scaleY = positiveNumber(bounds.height / unscaledHeight, 1);
    var localX = markerBounds.left - mirrorBounds.left - Number(element.scrollLeft || 0);
    var localY = markerBounds.top - mirrorBounds.top - Number(element.scrollTop || 0);
    return {
      left: bounds.left + localX * scaleX,
      top: bounds.top + localY * scaleY,
      width: scaleX,
      height: caretLineHeight(style) * scaleY,
    };
  }

  function selectionCaretRect() {
    var selection = window.getSelection ? window.getSelection() : null;
    if (!selection || selection.rangeCount <= 0) {
      return null;
    }
    var range = selection.getRangeAt(0).cloneRange();
    range.collapse(true);
    var rects = range.getClientRects();
    if (rects.length > 0) {
      return rects[0];
    }
    var rect = range.getBoundingClientRect();
    if (rect && (rect.left || rect.top || rect.width || rect.height)) {
      return rect;
    }
    return null;
  }

  var active = document.activeElement;
  if (isTextControl(active)) {
    emit(textControlCaretRect(active));
    return;
  }
  var selectionRect = selectionCaretRect();
  if (selectionRect) {
    emit(selectionRect);
    return;
  }
  // No text field focused and no selection caret -- e.g. the click that focuses
  // the field hasn't reached the page yet, so activeElement is still <body>.
  // Emitting its rect would report a bogus (0, 0) that the focus pre-probe then
  // caches as the caret. Only fall back for genuinely editable hosts;
  // otherwise emit nothing and let the caller keep polling until focus lands.
  if (active && active.isContentEditable && active.getBoundingClientRect) {
    var activeRect = active.getBoundingClientRect();
    emit({ left: activeRect.left, top: activeRect.top, width: 1, height: activeRect.height || 16 });
  }
})();
