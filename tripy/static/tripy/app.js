"use strict";

for (const form of document.querySelectorAll("[data-filter-form]")) {
  for (const select of form.querySelectorAll("select")) {
    select.addEventListener("change", () => form.requestSubmit());
  }
}

for (const form of document.querySelectorAll("[data-step-form]")) {
  const transport = form.querySelector("#id_transport");
  function showTransportFields() {
    for (const field of form.querySelectorAll('[data-field="transport-only"]')) {
      field.hidden = !transport.value && !field.classList.contains("field-invalid");
      for (const input of field.querySelectorAll("input")) {
        input.disabled = field.hidden;
      }
    }
  }
  transport.addEventListener("change", showTransportFields);
  showTransportFields();
}

for (const finder of document.querySelectorAll("[data-place-finder]")) {
  const input = finder.querySelector("[data-place-query]");
  const value = finder.querySelector("[data-place-id]");
  const list = finder.querySelector("[role=listbox]");
  const status = finder.querySelector("[data-place-status]");
  let matches = [];
  let active = -1;
  let controller;
  let timer;

  function close() {
    clearTimeout(timer);
    controller?.abort();
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  }

  function report(message = "") {
    status.textContent = message;
    status.hidden = !message;
  }

  function select(index) {
    const place = matches[index];
    value.value = place.id;
    input.value = place.label;
    report();
    close();
  }

  async function search(query) {
    const pending = new AbortController();
    controller = pending;
    try {
      const url = new URL(finder.dataset.searchUrl, window.location.href);
      url.searchParams.set("q", query);
      const response = await fetch(url, { signal: pending.signal });
      if (!response.ok) throw new Error("Failed to load places");
      const result = await response.json();
      if (pending.signal.aborted) return;
      matches = result.places;
      const rows = matches.map((place, index) => {
        const row = document.createElement("li");
        row.id = `${list.id}-${index}`;
        row.textContent = place.label;
        row.setAttribute("role", "option");
        row.setAttribute("aria-selected", "false");
        row.addEventListener("mousedown", event => event.preventDefault());
        row.addEventListener("click", () => select(index));
        return row;
      });
      list.replaceChildren(...rows);
      list.hidden = !rows.length;
      input.setAttribute("aria-expanded", String(!list.hidden));
      report(rows.length ? "" : "Место не найдено. Проверьте название или добавьте его в справочник.");
    } catch (error) {
      if (error.name !== "AbortError") report("Не удалось загрузить список. Повторите поиск.");
    }
  }

  function schedule() {
    close();
    report();
    const query = input.value.trim();
    if (query.length >= 2 && !value.value) timer = setTimeout(() => search(query), 170);
  }

  input.addEventListener("input", () => {
    value.value = "";
    schedule();
  });
  input.addEventListener("focus", schedule);
  input.addEventListener("blur", close);
  input.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      close();
      return;
    }
    if (list.hidden) return;
    const rows = [...list.children];
    if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      const direction = event.key === "ArrowDown" ? 1 : -1;
      active = active < 0 && direction < 0 ? rows.length - 1 : (active + direction + rows.length) % rows.length;
      rows.forEach((row, index) => row.setAttribute("aria-selected", String(index === active)));
      input.setAttribute("aria-activedescendant", rows[active].id);
      rows[active].scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter") {
      event.preventDefault();
      select(active < 0 ? 0 : active);
    }
  });
  if ("missing" in finder.dataset) value.value = "";
}
