(() => {
  const $ = (selector) => document.querySelector(selector);
  const input = $("#redact-input");
  const drop = $("#redact-drop");
  const fileBar = $("#redact-file");
  const fileName = $("#redact-file-name");
  const warningsBox = $("#redact-warnings");
  const drawHint = $("#draw-hint");
  const pagesBox = $("#redact-pages");
  const textBox = $("#redact-text");
  const viewToggle = $("#redact-view-toggle");
  const ruleForm = $("#rule-form");
  const ruleText = $("#rule-text");
  const ruleReplacement = $("#rule-replacement");
  const ruleList = $("#rule-list");
  const suggestionsBlock = $("#suggestions-block");
  const suggestionsBox = $("#suggestions");
  const toggleAll = $("#toggle-all");
  const flatten = $("#flatten");
  const verification = $("#verification");
  const download = $("#redact-download");
  const outputName = $("#redact-output-name");
  const status = $("#redact-status");

  const state = {
    id: null, pages: [], rules: [], suggestions: [], categories: [], areas: [],
    result: null, mode: "original", seq: 0, pending: false,
  };

  // ------------------------------------------------------------------ tabs
  function showTab() {
    const tab = location.hash === "#redact" ? "redact" : "combine";
    document.querySelectorAll("[data-view]").forEach((view) => { view.hidden = view.dataset.view !== tab; });
    document.querySelectorAll(".tab").forEach((link) => link.classList.toggle("active", link.dataset.tab === tab));
    document.title = tab === "redact" ? "Redact for AI - PDF Combiner" : "PDF Combiner";
  }
  window.addEventListener("hashchange", showTab);
  showTab();

  // ------------------------------------------------------------------ helpers
  function setStatus(message, kind = "") {
    status.textContent = message;
    status.className = `status ${kind}`;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function activeRules() {
    const picked = state.suggestions.filter((item) => item.enabled)
      .map((item) => ({ text: item.value, replacement: item.replacement }));
    return [...state.rules, ...picked];
  }

  // ------------------------------------------------------------------ open / close
  async function openFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".pdf")) { setStatus("That file is not a PDF.", "error"); return; }
    await forget();
    setStatus("Reading the PDF and looking for sensitive details...");
    const form = new FormData();
    form.append("file", file, file.name);
    try {
      const response = await fetch("/redact/upload", { method: "POST", body: form });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.error || "The PDF could not be read.");
      Object.assign(state, {
        id: payload.id, pages: payload.pages, suggestions: payload.suggestions,
        categories: payload.categories, areas: [], result: null, mode: "original",
      });
      outputName.value = `${file.name.replace(/\.pdf$/i, "")}-redacted`;
      fileName.textContent = `${file.name} · ${payload.page_count} page${payload.page_count === 1 ? "" : "s"}`;
      warningsBox.innerHTML = "";
      payload.warnings.forEach((text) => warningsBox.append(el("p", "warning", text)));
      drop.hidden = true;
      fileBar.hidden = false;
      viewToggle.hidden = false;
      setStatus(payload.suggestions.length
        ? `Found ${payload.suggestions.length} item${payload.suggestions.length === 1 ? "" : "s"} that may be sensitive. Review them on the right.`
        : "Nothing was detected automatically. Add words to hide, or drag boxes on the pages.");
      renderAll();
      scheduleApply(0);
    } catch (error) {
      setStatus(error.message, "error");
    }
  }

  async function forget() {
    if (!state.id) return;
    const id = state.id;
    state.id = null;
    fetch(`/redact/${id}`, { method: "DELETE", keepalive: true }).catch(() => {});
  }

  function reset() {
    forget();
    Object.assign(state, { pages: [], suggestions: [], areas: [], result: null, mode: "original" });
    drop.hidden = false;
    fileBar.hidden = true;
    viewToggle.hidden = true;
    warningsBox.innerHTML = "";
    verification.hidden = true;
    download.disabled = true;
    outputName.value = "redacted-document";
    setStatus("");
    renderAll();
  }

  // ------------------------------------------------------------------ rules & suggestions
  function renderRules() {
    ruleList.innerHTML = "";
    state.rules.forEach((rule, index) => {
      const row = el("div", "rule-item");
      const what = el("div", "rule-what");
      what.append(el("strong", "", rule.text));
      what.append(el("span", rule.replacement ? "rule-to" : "rule-to blackout", rule.replacement ? `→ ${rule.replacement}` : "→ blacked out"));
      row.append(what);
      const count = state.result?.counts?.[rule.text.trim()];
      if (count !== undefined) row.append(el("span", count ? "badge" : "badge missing", count ? `${count} found` : "not found"));
      const remove = el("button", "remove", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", `Stop hiding ${rule.text}`);
      remove.addEventListener("click", () => { state.rules.splice(index, 1); changed(); });
      row.append(remove);
      ruleList.append(row);
    });
  }

  function renderSuggestions() {
    suggestionsBlock.hidden = state.suggestions.length === 0;
    suggestionsBox.innerHTML = "";
    state.categories.forEach(({ category, label }) => {
      const items = state.suggestions.filter((item) => item.category === category);
      if (!items.length) return;
      const group = el("div", "suggestion-group");
      group.append(el("div", "group-label", label));
      items.forEach((item) => {
        const row = el("label", "suggestion");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = item.enabled;
        box.addEventListener("change", () => { item.enabled = box.checked; changed(); });
        const value = el("span", "suggestion-value", item.value);
        value.title = `Page ${item.pages.join(", ")} · ${item.count} time${item.count === 1 ? "" : "s"}`;
        const replacement = document.createElement("input");
        replacement.className = "suggestion-replacement";
        replacement.value = item.replacement;
        replacement.placeholder = "black out";
        replacement.setAttribute("aria-label", `Replacement for ${item.value}`);
        replacement.addEventListener("input", () => { item.replacement = replacement.value; changed(false); });
        row.append(box, value, replacement);
        group.append(row);
      });
      suggestionsBox.append(group);
    });
    toggleAll.textContent = state.suggestions.every((item) => item.enabled) ? "Clear all" : "Select all";
  }

  ruleForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = ruleText.value.trim();
    if (!text) { ruleText.focus(); return; }
    if (!state.rules.some((rule) => rule.text.toLowerCase() === text.toLowerCase())) {
      state.rules.push({ text, replacement: ruleReplacement.value.trim() });
    }
    ruleText.value = "";
    ruleReplacement.value = "";
    ruleText.focus();
    changed();
  });

  toggleAll.addEventListener("click", () => {
    const enable = !state.suggestions.every((item) => item.enabled);
    state.suggestions.forEach((item) => { item.enabled = enable; });
    changed();
  });

  flatten.addEventListener("change", () => changed(false));

  // ------------------------------------------------------------------ pages
  function pageUrl(index, view) {
    const version = view === "redacted" ? `&v=${state.result?.version || 0}` : "";
    return `/redact/${state.id}/page/${index}.png?view=${view}${version}`;
  }

  function renderPages() {
    pagesBox.innerHTML = "";
    textBox.hidden = state.mode !== "text" || !state.id;
    pagesBox.hidden = state.mode === "text" || !state.id;
    drawHint.hidden = state.mode !== "original" || !state.id;
    viewToggle.querySelectorAll("button").forEach((button) => button.classList.toggle("active", button.dataset.viewMode === state.mode));
    if (!state.id) return;
    if (state.mode === "text") {
      textBox.textContent = state.result
        ? state.result.text.map((text, index) => `──── Page ${index + 1} ────\n${text.trim() || "(no text on this page)"}`).join("\n\n")
        : "Working...";
      return;
    }
    const view = state.mode === "redacted" && state.result ? "redacted" : "original";
    state.pages.forEach((page, index) => {
      const wrap = el("figure", "page");
      wrap.style.aspectRatio = `${page.width} / ${page.height}`;
      const img = document.createElement("img");
      img.loading = "lazy";
      img.alt = `Page ${index + 1}`;
      img.src = pageUrl(index, view);
      wrap.append(img);
      if (view === "original") wrap.append(buildOverlay(index, page));
      wrap.append(el("figcaption", "", `Page ${index + 1}`));
      pagesBox.append(wrap);
    });
  }

  function placeBox(node, page, rect) {
    node.style.left = `${(rect.x0 / page.width) * 100}%`;
    node.style.top = `${(rect.y0 / page.height) * 100}%`;
    node.style.width = `${((rect.x1 - rect.x0) / page.width) * 100}%`;
    node.style.height = `${((rect.y1 - rect.y0) / page.height) * 100}%`;
  }

  function buildOverlay(index, page) {
    const overlay = el("div", "overlay");
    (state.result?.matches?.[index] || []).forEach((match) => {
      const box = el("div", match.replacement ? "mark replace" : "mark remove");
      box.title = match.replacement ? `${match.rule} → ${match.replacement}` : `${match.rule} → blacked out`;
      placeBox(box, page, match);
      overlay.append(box);
    });
    state.areas.forEach((area, areaIndex) => {
      if (area.page !== index) return;
      const box = el("div", "mark area");
      box.title = "Click to remove this box";
      placeBox(box, page, area);
      box.addEventListener("pointerdown", (event) => {
        event.stopPropagation();
        state.areas.splice(areaIndex, 1);
        changed();
      });
      overlay.append(box);
    });

    let start = null;
    let draft = null;
    const toPdf = (event) => {
      const bounds = overlay.getBoundingClientRect();
      return {
        x: Math.min(Math.max((event.clientX - bounds.left) / bounds.width, 0), 1) * page.width,
        y: Math.min(Math.max((event.clientY - bounds.top) / bounds.height, 0), 1) * page.height,
      };
    };
    const current = (point) => ({
      page: index,
      x0: Math.min(start.x, point.x), y0: Math.min(start.y, point.y),
      x1: Math.max(start.x, point.x), y1: Math.max(start.y, point.y),
    });
    overlay.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      overlay.setPointerCapture(event.pointerId);
      start = toPdf(event);
      draft = el("div", "mark area draft");
      overlay.append(draft);
    });
    overlay.addEventListener("pointermove", (event) => {
      if (start) placeBox(draft, page, current(toPdf(event)));
    });
    const finish = (event) => {
      if (!start) return;
      const rect = current(toPdf(event));
      start = null;
      draft.remove();
      if (rect.x1 - rect.x0 > 3 && rect.y1 - rect.y0 > 3) {
        state.areas.push(rect);
        changed();
      }
    };
    overlay.addEventListener("pointerup", finish);
    overlay.addEventListener("pointercancel", () => { start = null; draft?.remove(); });
    return overlay;
  }

  viewToggle.addEventListener("click", (event) => {
    const mode = event.target.closest("button")?.dataset.viewMode;
    if (!mode || mode === state.mode) return;
    state.mode = mode;
    renderPages();
  });

  // ------------------------------------------------------------------ apply & verify
  let timer = null;

  function changed(rerender = true) {
    state.pending = true;
    download.disabled = true;
    if (rerender) { renderRules(); renderSuggestions(); }
    scheduleApply();
  }

  function scheduleApply(delay = 450) {
    clearTimeout(timer);
    state.pending = true;
    download.disabled = true;
    timer = setTimeout(apply, delay);
  }

  async function apply() {
    if (!state.id) return;
    const seq = ++state.seq;
    setStatus("Applying redactions and checking the result...");
    try {
      const response = await fetch(`/redact/${state.id}/apply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rules: activeRules(), areas: state.areas, flatten: flatten.checked }),
      });
      const payload = await response.json().catch(() => ({}));
      if (seq !== state.seq) return;
      if (!response.ok) throw new Error(payload.error || "The redactions could not be applied.");
      state.result = payload;
      state.pending = false;
      renderRules();
      renderPages();
      renderVerification();
      download.disabled = false;
      setStatus("");
    } catch (error) {
      if (seq === state.seq) setStatus(error.message, "error");
    }
  }

  function renderVerification() {
    const report = state.result?.verification;
    verification.hidden = !report;
    if (!report) return;
    verification.innerHTML = "";
    verification.className = `verification ${report.ok ? "ok" : "bad"}`;
    const missing = activeRules().filter((rule) => state.result.counts[rule.text.trim()] === 0);
    if (report.ok) {
      verification.append(el("strong", "", "✓ Checked"));
      const detail = report.checked
        ? `None of the ${report.checked} item${report.checked === 1 ? "" : "s"} you chose remain anywhere in the file's text.`
        : "No words chosen yet. Hidden data has still been removed.";
      verification.append(el("p", "", `${detail} Properties, attachments, comments, links and bookmarks are gone.`));
    } else {
      verification.append(el("strong", "", "Still in the file"));
      report.remaining.forEach((item) => verification.append(el("p", "", `“${item.text}” on page ${item.pages.join(", ")}`)));
      report.leftovers.forEach((item) => verification.append(el("p", "", `Hidden ${item} could not be removed.`)));
      verification.append(el("p", "small", "It may be split across lines or drawn unusually. Draw a box over it, or turn on Convert pages to images."));
    }
    if (missing.length) {
      verification.append(el("p", "small", `Not found anywhere: ${missing.map((rule) => `“${rule.text}”`).join(", ")}. Check the spelling, or that the page isn't a scan.`));
    }
    download.querySelector("span").textContent = report.ok ? "Download safe PDF" : "Download anyway";
  }

  download.addEventListener("click", () => {
    if (!state.id || state.pending) return;
    const link = document.createElement("a");
    link.href = `/redact/${state.id}/download?name=${encodeURIComponent(outputName.value || "redacted-document")}`;
    document.body.append(link);
    link.click();
    link.remove();
    setStatus("Downloaded. Open it once to check it before you share it.", "success");
  });

  // ------------------------------------------------------------------ wiring
  function renderAll() {
    renderRules();
    renderSuggestions();
    renderPages();
  }

  ["dragenter", "dragover"].forEach((name) => drop.addEventListener(name, (event) => {
    event.preventDefault(); drop.classList.add("dragging");
  }));
  ["dragleave", "drop"].forEach((name) => drop.addEventListener(name, (event) => {
    event.preventDefault(); drop.classList.remove("dragging");
  }));
  drop.addEventListener("drop", (event) => openFile(event.dataTransfer.files[0]));
  input.addEventListener("change", () => { openFile(input.files[0]); input.value = ""; });
  $("#redact-close").addEventListener("click", reset);
  window.addEventListener("pagehide", forget);
  renderAll();
})();
