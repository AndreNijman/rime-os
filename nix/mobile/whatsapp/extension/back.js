// Back, for WhatsApp Web on a phone. The page has no back button; its own shortcut for "close chat" is Escape, which
// also closes a drawer, a menu or a photo. The button and the shell's back gesture (Alt+Left) both press it.
"use strict";

const pressEscape = () => {
  const target = document.activeElement ?? document.body;
  for (const type of ["keydown", "keyup"]) {
    // WhatsApp matches on the old numeric code.
    target.dispatchEvent(
      new KeyboardEvent(type, { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true }),
    );
  }
};

// Capture, so that neither the page nor the browser's history sees it.
window.addEventListener(
  "keydown",
  (event) => {
    if (event.key !== "ArrowLeft" || !event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    pressEscape();
  },
  true,
);

document.addEventListener("DOMContentLoaded", () => {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", "M20 11H7.8l5.6-5.6L12 4l-8 8 8 8 1.4-1.4L7.8 13H20z");
  path.setAttribute("fill", "currentColor");
  svg.append(path);

  const button = document.createElement("button");
  button.id = "rime-back";
  button.type = "button";
  button.setAttribute("aria-label", "Back");
  button.append(svg);
  // Keep the focus where it is, so the keyboard does not flash and Escape goes to the open chat.
  button.addEventListener("pointerdown", (event) => event.preventDefault());
  button.addEventListener("mousedown", (event) => event.preventDefault());
  button.addEventListener("click", pressEscape);
  document.body.append(button);
});
