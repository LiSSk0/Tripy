"use strict";

for (const map of document.querySelectorAll("[data-trip-map]")) {
  const viewport = map.querySelector("[data-map-viewport]");
  const svg = map.querySelector("[data-map-svg]");
  const tooltip = map.querySelector("[data-map-tooltip]");
  const label = map.querySelector("[data-map-name]");
  const visits = map.querySelector("[data-map-visits]");
  const zoomIn = map.querySelector("[data-map-zoom-in]");
  const zoomOut = map.querySelector("[data-map-zoom-out]");
  const reset = map.querySelector("[data-map-reset]");
  const { x, y, width, height } = svg.viewBox.baseVal;
  const scales = [1, 1.5, 2, 3, 4, 6, 8];
  const plural = new Intl.PluralRules("ru");
  const visitWords = { one: "посещение", few: "посещения", many: "посещений" };
  let level = 0;
  let view = { x, y, width, height };
  let active;
  let drag;

  function applyView(nextX, nextY) {
    view.x = Math.min(x + width - view.width, Math.max(x, nextX));
    view.y = Math.min(y + height - view.height, Math.max(y, nextY));
    svg.setAttribute("viewBox", [view.x, view.y, view.width, view.height].join(" "));
  }

  function hideTooltip() {
    active?.removeAttribute("data-map-active");
    active = null;
    tooltip.hidden = true;
  }

  function showTooltip(region, clientX, clientY) {
    if (!region || !svg.contains(region)) {
      hideTooltip();
      return;
    }
    if (region !== active) {
      active?.removeAttribute("data-map-active");
      active = region;
      active.setAttribute("data-map-active", "");
      const count = Number(region.dataset.visits);
      label.textContent = region.dataset.name;
      const stay = "home" in region.dataset ? "Страна проживания · " : "";
      visits.textContent = `${stay}${count.toLocaleString("ru-RU")} ${visitWords[plural.select(count)]}`;
      tooltip.hidden = false;
    }
    const bounds = viewport.getBoundingClientRect();
    const tx = clientX - bounds.left + 12;
    const ty = clientY - bounds.top + 16;
    const left = Math.max(8, Math.min(tx, bounds.width - tooltip.offsetWidth - 8));
    const above = ty + tooltip.offsetHeight > bounds.height - 8;
    const top = above ? Math.max(8, ty - tooltip.offsetHeight - 28) : ty;
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
  }

  function setZoom(next, point = { x: view.x + view.width / 2, y: view.y + view.height / 2 }) {
    const nextLevel = Math.max(0, Math.min(scales.length - 1, next));
    const ratio = scales[level] / scales[nextLevel];
    level = nextLevel;
    view.width = width / scales[level];
    view.height = height / scales[level];
    applyView(point.x - (point.x - view.x) * ratio, point.y - (point.y - view.y) * ratio);
    zoomIn.disabled = level === scales.length - 1;
    zoomOut.disabled = reset.disabled = level === 0;
    viewport.toggleAttribute("data-zoomed", level > 0);
    hideTooltip();
  }

  zoomIn.addEventListener("click", () => setZoom(level + 1));
  zoomOut.addEventListener("click", () => setZoom(level - 1));
  reset.addEventListener("click", () => setZoom(0));
  svg.addEventListener("dblclick", event => {
    const matrix = svg.getScreenCTM();
    if (!matrix) return;
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    setZoom(level + 1, point);
  });

  svg.addEventListener("pointerdown", event => {
    if (!event.isPrimary || event.button !== 0) return;
    const matrix = svg.getScreenCTM();
    if (!matrix) return;
    drag = {
      id: event.pointerId, clientX: event.clientX, clientY: event.clientY,
      x: view.x, y: view.y, pixelsPerUnit: matrix.a, moved: false,
    };
    if (level > 0) svg.setPointerCapture(event.pointerId);
  });

  svg.addEventListener("pointermove", event => {
    if (drag?.id === event.pointerId) {
      const dx = event.clientX - drag.clientX;
      const dy = event.clientY - drag.clientY;
      if (!drag.moved && Math.hypot(dx, dy) < 5) return;
      drag.moved = true;
      hideTooltip();
      if (level > 0) {
        viewport.setAttribute("data-dragging", "");
        applyView(drag.x - dx / drag.pixelsPerUnit, drag.y - dy / drag.pixelsPerUnit);
      }
    } else if (event.pointerType === "mouse" && !drag) {
      showTooltip(event.target.closest("[data-map-region]"), event.clientX, event.clientY);
    }
  });

  function finishDrag(event) {
    if (drag?.id !== event.pointerId) return;
    const moved = drag.moved;
    drag = null;
    viewport.removeAttribute("data-dragging");
    if (event.type === "pointerup" && !moved) {
      const target = document.elementFromPoint(event.clientX, event.clientY);
      showTooltip(target?.closest("[data-map-region]"), event.clientX, event.clientY);
    }
  }

  svg.addEventListener("pointerup", finishDrag);
  svg.addEventListener("pointercancel", finishDrag);
  svg.addEventListener("lostpointercapture", finishDrag);
  svg.addEventListener("pointerleave", event => {
    if (!svg.hasPointerCapture(event.pointerId)) {
      finishDrag(event);
      hideTooltip();
    }
  });

  setZoom(0);
  map.querySelector("[data-map-controls]").hidden = false;
}
