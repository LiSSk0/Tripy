"use strict";

for (const form of document.querySelectorAll("[data-backup-prepare]")) {
  const button = form.querySelector('button[type="submit"]');
  const status = document.querySelector("[data-backup-status]");

  function report(message, failed = false) {
    status.hidden = false;
    status.textContent = message;
    status.toggleAttribute("data-failed", failed);
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    report("Готовим резервную копию…");
    try {
      const request = await fetch(form.dataset.backupPrepare, { method: "POST", body: new FormData(form) });
      if (!request.ok && request.status !== 409) throw new Error();
      const job = await request.json();
      if (job.error) {
        report(job.error, true);
        return;
      }
      while (true) {
        const reply = await fetch(job.status, { cache: "no-store" });
        if (!reply.ok) throw new Error();
        const progress = await reply.json();
        if (progress.phase === "ready") {
          report("Резервная копия готова. Начинаем скачивание.");
          const link = document.createElement("a");
          link.href = job.download;
          link.download = "";
          document.body.append(link);
          link.click();
          link.remove();
          return;
        }
        if (progress.phase === "error") throw new Error();
        report(progress.phase === "check" ? "Проверяем резервную копию…" : `Копируем базу… ${progress.percent}%`);
        await new Promise(resolve => setTimeout(resolve, 900));
      }
    } catch {
      report("Не удалось скачать резервную копию. Попробуйте ещё раз.", true);
    } finally {
      button.disabled = false;
    }
  });
}

for (const form of document.querySelectorAll("[data-restore-form]")) {
  form.addEventListener("submit", () => {
    form.querySelector('button[type="submit"]').disabled = true;
    form.querySelector("[data-restore-status]").hidden = false;
  });
}

for (const form of document.querySelectorAll("[data-filter-form]")) {
  for (const select of form.querySelectorAll("select")) {
    select.addEventListener("change", () => form.requestSubmit());
  }
}

for (const form of document.querySelectorAll("[data-step-form]")) {
  const picker = form.querySelector("[data-transport-picker]");
  const transportFields = form.querySelectorAll('[data-field="transport-only"]');
  const transferDates = form.querySelector("[data-transfer-dates]");
  const transferArrival = form.querySelector("#id_transfer_arrival");
  const stayStart = form.querySelector("#id_arrival");
  const stayEnd = form.querySelector("#id_leaving");
  const timezonePair = form.querySelector("[data-timezone-pair]");
  const offsets = [form.querySelector("#id_departure_offset"), form.querySelector("#id_arrival_offset")];
  function showTimezones() {
    const zones = ["origin", "destination"].map((field, index) => {
      const offset = offsets[index];
      return offset.value ? offset.selectedOptions[0].textContent
        : form.querySelector(`#id_${field}`).closest("[data-place-finder]").dataset.timezone;
    });
    timezonePair.textContent = zones.filter(Boolean).join(" → ");
    timezonePair.hidden = !zones.some(Boolean);
  }
  function syncStay() {
    if (!stayStart) return;
    const hasTransfer = Boolean(picker.querySelector("input:checked")?.value);
    if (hasTransfer) stayStart.value = transferArrival.value;
    stayStart.readOnly = hasTransfer;
    stayStart.required = !hasTransfer;
    stayEnd.min = stayStart.value;
  }

  function showTransportFields() {
    const transport = picker.querySelector("input:checked")?.value;
    for (const field of transportFields) {
      const hasError = field.matches(".field-invalid") || field.querySelector(".field-invalid");
      field.hidden = !transport && !hasError;
      for (const input of field.querySelectorAll("input, select")) {
        input.disabled = field.hidden;
      }
    }
    for (const input of transferDates.querySelectorAll("input")) {
      input.required = Boolean(transport);
    }
    form.querySelector("#id_origin_search").setAttribute("aria-required", String(Boolean(transport)));
    syncStay();
  }
  picker.addEventListener("change", showTransportFields);
  transferArrival.addEventListener("input", syncStay);
  stayStart?.addEventListener("input", syncStay);
  form.addEventListener("placechange", showTimezones);
  offsets.forEach(offset => offset.addEventListener("change", showTimezones));
  showTransportFields();
  showTimezones();
}

for (const budget of document.querySelectorAll("[data-budget]")) {
  const rows = budget.querySelector("[data-budget-rows]");
  const empty = budget.querySelector("[data-budget-empty]");
  const add = budget.querySelector("[data-budget-add]");
  const template = budget.querySelector("[data-budget-template]");
  const total = budget.querySelector("[data-budget-total]");
  const error = budget.querySelector("[data-budget-error]");
  const token = budget.querySelector('[name="csrfmiddlewaretoken"]').value;
  const rubles = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
  let editorIndex = 0;

  function refreshBudget() {
    const saved = [...rows.querySelectorAll("[data-kopecks]")];
    const kopecks = saved.reduce((sum, row) => sum + Number(row.dataset.kopecks), 0);
    const fraction = kopecks % 100;
    total.textContent = rubles.format(Math.floor(kopecks / 100))
      + (fraction ? `,${String(fraction).padStart(2, "0")}` : "") + "\u00a0₽";
    empty.hidden = Boolean(rows.querySelector("[data-budget-row], [data-budget-draft]"));
  }

  function report(target, message = "") {
    target.textContent = message;
    target.hidden = !message;
  }

  function post(url, body) {
    return fetch(url, { method: "POST", body, headers: { Accept: "application/json", "X-CSRFToken": token } });
  }

  function openEditor(url, original) {
    const row = template.content.firstElementChild.cloneNode(true);
    const form = row.querySelector("form");
    const title = row.querySelector('[name="title"]');
    const amount = row.querySelector('[name="amount"]');
    const rowError = row.querySelector(".budget-error");
    form.id = `budget-editor-${++editorIndex}`;
    form.action = url;
    for (const input of [title, amount]) {
      input.id = `${form.id}-${input.name}`;
      input.setAttribute("form", form.id);
    }

    if (original) {
      row.dataset.kopecks = original.dataset.kopecks;
      title.value = original.querySelector("[data-budget-title]").textContent;
      amount.value = String(Number(row.dataset.kopecks) / 100).replace(".", ",");
      original.replaceWith(row);
    } else {
      empty.before(row);
    }
    refreshBudget();
    title.focus();

    row.querySelector("[data-budget-cancel]").addEventListener("click", () => {
      if (original) {
        row.replaceWith(original);
        original.querySelector("[data-budget-edit]").focus();
      } else {
        row.remove();
        add.focus();
      }
      refreshBudget();
    });

    form.addEventListener("submit", async event => {
      event.preventDefault();
      report(rowError);
      const body = new FormData(form);
      const controls = [...form.elements];
      controls.forEach(control => { control.disabled = true; });
      try {
        const response = await post(form.action, body);
        const data = await response.json();
        if (response.ok) {
          const rendered = document.createElement("tbody");
          rendered.innerHTML = data.row;
          const saved = rendered.firstElementChild;
          row.replaceWith(saved);
          saved.querySelector("[data-budget-edit]").focus();
          refreshBudget();
        } else if (data.errors) {
          report(rowError, Object.values(data.errors).flat().map(item => item.message).join(" "));
        } else {
          throw new Error("Budget save failed");
        }
      } catch {
        report(rowError, "Не удалось сохранить строку. Попробуйте ещё раз.");
      } finally {
        controls.forEach(control => { control.disabled = false; });
      }
    });
  }

  budget.addEventListener("click", async event => {
    const action = event.target.closest("[data-budget-add], [data-budget-edit], [data-budget-delete]");
    if (!action || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    report(error);
    const row = action.closest("[data-budget-row]");
    if (row?.hasAttribute("aria-busy")) return;
    if (!("budgetDelete" in action.dataset)) {
      openEditor(action.href, row);
      return;
    }
    row.setAttribute("aria-busy", "true");
    try {
      const response = await post(action.href);
      if (!response.ok) throw new Error("Budget delete failed");
      row.remove();
      add.focus();
      refreshBudget();
    } catch {
      report(error, "Не удалось удалить трату. Попробуйте ещё раз.");
    } finally {
      row.removeAttribute("aria-busy");
    }
  });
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
    setTimezone(place.timezone);
    report();
    close();
  }

  function setTimezone(timezone) {
    finder.dataset.timezone = timezone || "";
    finder.dispatchEvent(new Event("placechange", { bubbles: true }));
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
    setTimezone("");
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
