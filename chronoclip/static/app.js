(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const VIEWS = { create: "Create", exports: "Exports", automations: "Daily Automations", longterm: "Long-Term Timelapses" };
  const LOGIN_URL = "/login?next=%2F";

  // The server's wall clock, so a page left open for days does not keep using the day it was loaded.
  const serverNow = () => new Date().toLocaleString("sv-SE", { timeZone: document.body.dataset.timezone });

  document.body.addEventListener("htmx:beforeSwap", (event) => {
    const { xhr, target } = event.detail;
    if (xhr.status >= 400) {
      // Show only Chronoclip's own error partials; a proxy's error page must not replace a list.
      event.detail.shouldSwap = /^\s*<div class="(toast|inline-error)/.test(xhr.responseText);
      if (!event.detail.shouldSwap && (serverConnected || target === notifications)) {
        const plain = xhr.getResponseHeader("Content-Type")?.startsWith("text/plain");
        toast("error", (plain && xhr.responseText) || "The server could not complete the request. Try again.");
      }
    } else if (confirmDialog.open && target.matches("#jobs-list, #automations-list, #longterm-list, #older-exports-list")) {
      // Swapping now would remove the button being confirmed, and htmx ignores removed elements.
      event.detail.shouldSwap = false;
      staleLists.add(`#${target.id}`);
    } else if (target.id === "activity" && $("#activity a:active, #queue-list button:active")) {
      // Replacing a pressed button would lose the click.
      event.detail.shouldSwap = false;
      refreshActivity();
    } else if (target.id === "longterm-list" && target.contains(document.activeElement?.closest(".build-form :is(input, select)"))) {
      // Replacing the form would discard the days being chosen; leaving it refreshes the list.
      event.detail.shouldSwap = false;
      staleLists.add("#longterm-list");
    }
  });
  document.body.addEventListener("htmx:sendError", (event) => {
    if (event.detail.target === notifications) toast("error", "Could not reach the server. Try again.");
  });

  // ---------- Notifications ----------
  const notifications = $("#notifications");

  // Success toasts clear themselves so they never keep covering controls; errors stay until dismissed.
  function dismissLater(element) {
    if (element?.classList.contains("toast-success")) setTimeout(() => element.remove(), 6000);
  }

  // Same markup as partials/message.html, built from its icons in #toast-template.
  function toast(kind, text) {
    const element = $("#toast-template .toast").cloneNode(true);
    element.classList.add(`toast-${kind}`);
    $(kind === "error" ? ".icon-check" : ".icon-circle-alert", element).remove();
    $("p", element).textContent = text;
    // A success must not hide an error that has not been dismissed.
    for (const old of $$(kind === "error" ? ".toast" : ".toast-success", notifications)) old.remove();
    notifications.append(element);
    dismissLater(element);
  }

  // ---------- Views ----------
  let currentView = null;
  const staleLists = new Set();
  const videoPlayer = $("#export-video-player");
  let interfaceReady = false;
  let automationCamerasLoaded = false;

  function showView(requested, { focus }) {
    const name = requested in VIEWS ? requested : "create";
    if (name === currentView) return;
    const previous = currentView;
    currentView = name;
    document.body.dataset.view = name;
    for (const view of Object.keys(VIEWS)) $(`#view-${view}`).hidden = view !== name;
    for (const link of $$("[data-view-link]")) {
      if (link.dataset.viewLink === name) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    document.title = `${VIEWS[name]} · Chronoclip`;
    if (previous === "exports") videoPlayer?.pause();
    if (previous === "create") setExpanded(false);
    refreshStaleLists();
    if (interfaceReady && name === "automations" && !automationCamerasLoaded) refreshList("#automation-camera-picker");
    if (focus) $(`#${name}-title`)?.focus();
  }

  window.addEventListener("hashchange", () => {
    // Other fragments, such as the skip link's #main, stay on the current view.
    const name = location.hash.slice(1) || "create";
    if (name in VIEWS) showView(name, { focus: true });
  });

  // ---------- Live updates ----------
  // Lists refresh only while visible; hidden ones are marked stale and load when shown.
  function refreshList(selector) {
    const element = $(selector);
    if (!element || !window.htmx) return;
    if (element.closest("[hidden]")) {
      staleLists.add(selector);
      return;
    }
    staleLists.delete(selector);
    window.htmx.trigger(element, "refresh");
  }

  function refreshStaleLists() {
    for (const selector of Array.from(staleLists)) refreshList(selector);
  }

  let activityTimer = null;
  let activityPending = false;
  function refreshActivity() {
    if (activityTimer) {
      activityPending = true;
      return;
    }
    if (window.htmx) window.htmx.trigger("#activity", "refresh");
    activityTimer = setTimeout(() => {
      activityTimer = null;
      if (activityPending) {
        activityPending = false;
        refreshActivity();
      }
    }, 1000);
  }

  function refreshAll() {
    refreshActivity();
    refreshList("#jobs-list");
    refreshList("#automations-list");
    refreshList("#longterm-list");
    if ($("#older-exports").open) refreshList("#older-exports-list");
  }

  const liveDot = $("#live-dot");
  const liveLabel = $("#live-label");
  let serverConnected = false;
  let storageLow = false;

  function renderConnectedState() {
    if (!serverConnected) return;
    liveDot?.classList.toggle("online", !storageLow);
    liveDot?.classList.toggle("storage-low", storageLow);
    liveDot?.classList.remove("offline");
    if (liveLabel) liveLabel.textContent = storageLow ? "Low disk space" : "Server connected";
  }

  let events = null;
  function connectEvents() {
    events = new EventSource("/api/events");
    events.addEventListener("open", () => {
      serverConnected = true;
      renderConnectedState();
    });
    events.addEventListener("state", refreshAll);
    events.addEventListener("progress", () => {
      if (!document.hidden) refreshActivity();
    });
    events.addEventListener("error", () => {
      serverConnected = false;
      liveDot?.classList.remove("online", "storage-low");
      liveDot?.classList.add("offline");
      if (liveLabel) liveLabel.textContent = "Reconnecting";
    });
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshActivity();
  });

  // Polling fallback while the event stream is down.
  setInterval(() => {
    if (serverConnected) return;
    // Browsers retry dropped connections, but give up after an HTTP error such as a proxy's 502.
    if (events?.readyState === EventSource.CLOSED) connectEvents();
    refreshAll();
  }, 10000);

  const seenFinished = new Set();
  let activityLoaded = false;
  function announceFinished(container) {
    for (const item of $$("[data-finished-id]", container)) {
      const id = item.dataset.finishedId;
      if (seenFinished.has(id)) continue;
      seenFinished.add(id);
      if (activityLoaded) toast(item.dataset.kind, item.textContent);
    }
    activityLoaded = true;
  }

  async function checkedFetch(url, options) {
    const response = await fetch(url, options);
    if (response.status === 401) {
      location.href = LOGIN_URL;
      throw new DOMException("Login required", "AbortError");
    }
    return response;
  }

  // ---------- Create: cameras ----------
  const form = $("#export-form");
  const sidebarCloseButton = $("#sidebar-close");
  const sidebarOpenButton = $("#sidebar-open");
  const drawerButton = $("#camera-drawer-button");
  const phoneQuery = window.matchMedia("(max-width: 859px)");
  let sidebarReturnFocus = null;

  function setSidebar(open, { returnFocus = true } = {}) {
    form.dataset.sidebar = open ? "open" : "closed";
    for (const button of [sidebarCloseButton, sidebarOpenButton, drawerButton]) {
      button?.setAttribute("aria-expanded", String(open));
    }
    $("#sidebar-backdrop").hidden = !(open && phoneQuery.matches);
    if (open && phoneQuery.matches) {
      sidebarReturnFocus = document.activeElement;
      $("#cameras-title").setAttribute("tabindex", "-1");
      $("#cameras-title").focus();
    } else if (!open && returnFocus) {
      (phoneQuery.matches ? sidebarReturnFocus || drawerButton : sidebarOpenButton)?.focus();
    }
  }

  sidebarCloseButton?.addEventListener("click", () => setSidebar(false));
  sidebarOpenButton?.addEventListener("click", () => {
    setSidebar(true);
    sidebarCloseButton.focus();
  });
  drawerButton?.addEventListener("click", () => setSidebar(true));
  $("#sidebar-backdrop")?.addEventListener("click", () => setSidebar(false));
  phoneQuery.addEventListener("change", () => setSidebar(!phoneQuery.matches && window.innerWidth >= 1100, { returnFocus: false }));

  function cameraInputs(root = form) {
    return $$('input[name="camera_ids"]', root);
  }
  function selectedCameras() {
    return cameraInputs().filter((input) => input.checked);
  }

  function updateSelection() {
    const all = cameraInputs();
    const selected = selectedCameras();
    $("#selection-count").textContent = all.length ? `${selected.length} of ${all.length} selected` : "0 selected";
    const selectAll = $("#select-all");
    selectAll.hidden = !all.length;
    selectAll.textContent = all.length && selected.length === all.length ? "Clear" : "Select all";
    $("#camera-summary-name").textContent = selected.length
      ? selected.map((input) => input.dataset.cameraName).join(", ")
      : "Choose cameras";
    $("#camera-summary-count").textContent = `${selected.length} selected`;
    updatePreviewCameraOptions();
    updateLongTermCameras();
    updateEstimate();
  }

  function updateLongTermCameras() {
    const select = $("#longterm-camera");
    const previous = select.value;
    select.replaceChildren(...cameraInputs().map((input) => new Option(input.dataset.cameraName, input.value)));
    if (cameraInputs().some((input) => input.value === previous)) select.value = previous;
  }

  $("#select-all")?.addEventListener("click", () => {
    const all = cameraInputs();
    const select = selectedCameras().length !== all.length;
    for (const input of all) input.checked = select;
    updateSelection();
  });

  // Camera list thumbnails: lazy, cached, and at most two requests at a time.
  const thumbnailUrls = new Map();
  const thumbnailQueue = [];
  let thumbnailsActive = 0;
  const thumbnailObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        thumbnailObserver.unobserve(entry.target);
        thumbnailQueue.push(entry.target.dataset.cameraId);
      }
      pumpThumbnails();
    },
    { rootMargin: "80px" },
  );

  function showCameraThumbnails(cameraId) {
    const url = thumbnailUrls.get(cameraId);
    if (!url) return;
    for (const slot of $$(".camera-thumb[data-camera-id]")) {
      if (slot.dataset.cameraId !== cameraId || slot.querySelector("img")) continue;
      const image = document.createElement("img");
      image.alt = "";
      image.src = url;
      slot.append(image);
    }
  }

  function pumpThumbnails() {
    while (thumbnailsActive < 2 && thumbnailQueue.length) {
      const cameraId = thumbnailQueue.shift();
      if (thumbnailUrls.has(cameraId)) {
        showCameraThumbnails(cameraId);
        continue;
      }
      thumbnailsActive += 1;
      thumbnailUrls.set(cameraId, "");
      checkedFetch(`/api/thumbnails/${encodeURIComponent(cameraId)}?timestamp=${encodeURIComponent(serverNow())}`)
        .then((response) => (response.ok ? response.blob() : null))
        .then((blob) => {
          if (blob) thumbnailUrls.set(cameraId, URL.createObjectURL(blob));
          showCameraThumbnails(cameraId);
        })
        .catch(() => {})
        .finally(() => {
          thumbnailsActive -= 1;
          pumpThumbnails();
        });
    }
  }

  function observeThumbnails(root) {
    for (const slot of $$(".camera-thumb[data-camera-id]", root)) {
      if (thumbnailUrls.get(slot.dataset.cameraId)) showCameraThumbnails(slot.dataset.cameraId);
      else thumbnailObserver.observe(slot);
    }
  }

  $("#refresh-cameras")?.addEventListener("click", () => {
    for (const url of thumbnailUrls.values()) if (url) URL.revokeObjectURL(url);
    thumbnailUrls.clear();
    for (const slot of $$(".camera-thumb img")) slot.remove();
  });

  // ---------- Create: range fields ----------
  const fullDayFields = $("#full-day-fields");
  const exactFields = $("#exact-fields");
  const dayInput = $("#full-day-date");
  const startDate = $("#start-date");
  const startTime = $("#start-time");
  const endDate = $("#end-date");
  const endTime = $("#end-time");
  const startValue = $("#start-value");
  const endValue = $("#end-value");

  document.addEventListener("focusin", (event) => {
    if (event.target.matches('#export-form input[type="date"], #history-filters input[type="date"]')) {
      event.target.max = serverNow().slice(0, 10);
    }
  });

  function rangeMode() {
    return $('input[name="range_mode"]:checked', form)?.value;
  }

  function addDays(isoDate, days) {
    const [year, month, day] = isoDate.split("-").map(Number);
    return new Date(Date.UTC(year, month - 1, day + days)).toISOString().slice(0, 10);
  }

  function formatDay(isoDate) {
    if (!isoDate) return "";
    const [year, month, day] = isoDate.split("-").map(Number);
    return new Date(Date.UTC(year, month - 1, day)).toLocaleDateString("en-US", {
      timeZone: "UTC", weekday: "short", month: "short", day: "numeric", year: "numeric",
    });
  }

  const pad = (value) => String(value).padStart(2, "0");
  const minutesToTime = (minutes) => `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
  function timeToMinutes(value) {
    const [hours, minutes] = (value || "").split(":").map(Number);
    return Number.isFinite(hours) && Number.isFinite(minutes) ? hours * 60 + minutes : null;
  }

  function syncExactValues() {
    startValue.value = startDate.value && startTime.value ? `${startDate.value}T${startTime.value}` : "";
    endValue.value = endDate.value && endTime.value ? `${endDate.value}T${endTime.value}` : "";
  }

  // Wall times in the server timezone, independent of the browser's timezone.
  function boundaryTimestamps() {
    if (rangeMode() === "exact") {
      return { start: startValue.value && `${startValue.value}:00`, end: endValue.value && `${endValue.value}:00` };
    }
    return {
      start: dayInput.value && `${dayInput.value}T00:00:00`,
      end: dayInput.value && `${addDays(dayInput.value, 1)}T00:00:00`,
    };
  }

  function updateRangeMode() {
    const exact = rangeMode() === "exact";
    fullDayFields.hidden = exact;
    exactFields.hidden = !exact;
  }

  // ---------- Create: timeline ruler ----------
  const ruler = $("#ruler");
  const rulerStart = $("#ruler-start");
  const rulerEnd = $("#ruler-end");
  const rulerNote = $("#ruler-note");
  const rulerStep = 5;

  function renderRuler(startMinutes, endMinutes) {
    rulerStart.value = String(startMinutes);
    rulerEnd.value = String(endMinutes);
    ruler.style.setProperty("--start", `${(startMinutes / 1440) * 100}%`);
    ruler.style.setProperty("--end", `${(endMinutes / 1440) * 100}%`);
    $("#ruler-start-label").textContent = minutesToTime(startMinutes);
    $("#ruler-end-label").textContent = minutesToTime(endMinutes);
    rulerStart.setAttribute("aria-valuetext", minutesToTime(startMinutes));
    rulerEnd.setAttribute("aria-valuetext", endMinutes === 1440 ? "24:00, midnight" : minutesToTime(endMinutes));
  }

  // Show the ruler only for ranges inside one displayed day; never clamp other ranges to it.
  function syncRulerFromFields() {
    let day = dayInput.value;
    let startMinutes = 0;
    let endMinutes = 1440;
    let representable = Boolean(day);
    let note = "";
    if (rangeMode() === "exact") {
      day = startDate.value;
      startMinutes = timeToMinutes(startTime.value);
      const sameDay = endDate.value === day;
      const nextMidnight = day && endDate.value === addDays(day, 1) && endTime.value === "00:00";
      endMinutes = nextMidnight ? 1440 : timeToMinutes(endTime.value);
      const complete = Boolean(day && endDate.value) && startMinutes !== null && endMinutes !== null;
      // Ranges ending before they start get the server's error instead of a note.
      if (complete && !sameDay && !nextMidnight && endDate.value > day) {
        note = "This range covers more than one day. Use the start and end fields to adjust it.";
      } else if (complete && endMinutes > startMinutes && (startMinutes % rulerStep || endMinutes % rulerStep)) {
        note = "The timeline moves in 5-minute steps. Use the time fields to adjust this range.";
      }
      representable = complete && (sameDay || nextMidnight) && endMinutes > startMinutes && !note;
    }
    $("#timeline-date").textContent = formatDay(day);
    ruler.hidden = !representable;
    $("#ruler-note-text").textContent = note;
    rulerNote.hidden = !note;
    if (representable) renderRuler(startMinutes, endMinutes);
  }

  function onRulerInput(event) {
    let startMinutes = Number(rulerStart.value);
    let endMinutes = Number(rulerEnd.value);
    if (startMinutes > endMinutes - rulerStep) {
      if (event.target === rulerStart) startMinutes = endMinutes - rulerStep;
      else endMinutes = startMinutes + rulerStep;
    }
    if (rangeMode() !== "exact") {
      const day = dayInput.value;
      $('input[name="range_mode"][value="exact"]', form).checked = true;
      startDate.value = day;
      updateRangeMode();
    }
    const day = startDate.value;
    startTime.value = minutesToTime(startMinutes);
    endDate.value = endMinutes === 1440 ? addDays(day, 1) : day;
    endTime.value = minutesToTime(endMinutes % 1440);
    startValue.dataset.edited = "true";
    syncExactValues();
    renderRuler(startMinutes, endMinutes);
    markFramesDirty(event.target === rulerStart ? ["start"] : ["end"]);
    scheduleSummary();
  }

  rulerStart.addEventListener("input", onRulerInput);
  rulerEnd.addEventListener("input", onRulerInput);
  rulerStart.addEventListener("change", () => refreshDirtyFrames());
  rulerEnd.addEventListener("change", () => refreshDirtyFrames());

  // ---------- Create: range summary and estimate ----------
  let elapsedSeconds = null;
  let summaryController = null;
  let summaryTimer = null;

  function formatClock(totalSeconds) {
    const seconds = Math.round(totalSeconds);
    return `${pad(Math.floor(seconds / 3600))}:${pad(Math.floor((seconds % 3600) / 60))}:${pad(seconds % 60)}`;
  }

  function formatDuration(totalSeconds, { short = false } = {}) {
    const seconds = Math.round(totalSeconds);
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const rest = seconds % 60;
    const parts = [];
    if (hours) parts.push(short ? `${hours} hr` : `${hours} hour${hours === 1 ? "" : "s"}`);
    if (minutes) parts.push(`${minutes} min`);
    if (rest && (short || !hours)) parts.push(`${rest} sec`);
    return parts.join(" ") || "0 sec";
  }

  function speedMultiplier(root) {
    return Number.parseInt($('input[name="speed"]:checked', root)?.value ?? "", 10) || null;
  }

  function updateEstimate() {
    const cameras = selectedCameras();
    const multiplier = speedMultiplier(form);
    const estimate = $("#estimate");
    const detail = $("#estimate-detail");
    estimate.textContent = elapsedSeconds && multiplier ? formatClock(elapsedSeconds / multiplier) : "--:--:--";
    if (!cameras.length) {
      detail.textContent = "Select at least one camera";
    } else if (cameras.length === 1) {
      detail.textContent = `1 MP4 · ${cameras[0].dataset.cameraName}`;
    } else {
      detail.textContent = `${cameras.length} MP4s · one per camera`;
    }
    $("#start-export-label").textContent = cameras.length > 1 ? `Start ${cameras.length} exports` : "Start export";
  }

  async function loadSummary() {
    summaryController?.abort();
    const controller = new AbortController();
    summaryController = controller;
    const params = new URLSearchParams({
      range_mode: rangeMode(), day: dayInput.value, start: startValue.value, end: endValue.value,
    });
    try {
      const response = await checkedFetch(`/api/range?${params}`, { signal: controller.signal });
      const summary = await response.json();
      elapsedSeconds = summary.elapsed_seconds;
      $("#range-duration").textContent = elapsedSeconds ? `${formatDuration(elapsedSeconds)} selected` : "No valid range";
      const rangeError = $("#range-error");
      rangeError.textContent = summary.error || "";
      rangeError.hidden = !summary.error;
      updateEstimate();
    } catch (error) {
      if (!(error instanceof DOMException && error.name === "AbortError")) {
        $("#range-duration").textContent = "Range unavailable";
      }
    }
  }

  function scheduleSummary() {
    clearTimeout(summaryTimer);
    summaryTimer = setTimeout(loadSummary, 250);
  }

  // ---------- Create: comparison viewer ----------
  const viewer = $("#viewer");
  const stage = $("#stage");
  const previewCamera = $("#preview-camera");
  const loadFramesButton = $("#load-frames");
  const refreshFramesButton = $("#load-previews");
  const compareRange = $("#compare-range");
  const frameTimers = { start: null, end: null };
  const frameControllers = { start: null, end: null };
  const frameDirty = { start: false, end: false };
  const frameCache = new Map();
  const frameDebounceMilliseconds = 350;
  let framesActivated = false;

  function updatePreviewCameraOptions() {
    const selected = selectedCameras();
    const choices = selected.length ? selected : cameraInputs();
    const previous = previewCamera.value;
    previewCamera.replaceChildren();
    for (const input of choices) previewCamera.append(new Option(input.dataset.cameraName || input.value, input.value));
    if (!choices.length) previewCamera.append(new Option("No camera", ""));
    if (choices.some((input) => input.value === previous)) previewCamera.value = previous;
    previewCamera.disabled = !choices.length;
    loadFramesButton.disabled = refreshFramesButton.disabled = !choices.length;
    $("#viewer-empty-text").textContent = choices.length
      ? "Load the start and end frames to compare them"
      : "Select a camera to compare its start and end frames";
    if (framesActivated && previewCamera.value !== previous) loadFrames();
  }

  function frameElement(boundary) {
    return $(`.frame-${boundary}`, viewer);
  }

  function clearFrame(boundary) {
    const frame = frameElement(boundary);
    frameControllers[boundary]?.abort();
    frameControllers[boundary] = null;
    const image = $("img", frame);
    if (image) {
      if (!image.dataset.cached) URL.revokeObjectURL(image.src);
      image.remove();
    }
    $(".frame-note", frame).textContent = "";
    frame.classList.remove("loading", "live");
  }

  function showFrame(boundary, entry, timestamp) {
    const frame = frameElement(boundary);
    clearFrame(boundary);
    const image = document.createElement("img");
    image.alt = `${boundary === "start" ? "Start" : "End"} frame from ${previewCamera.selectedOptions[0]?.text ?? "camera"}`;
    image.src = entry.url;
    image.dataset.cached = "true";
    frame.prepend(image);
    $(".frame-time", frame).textContent = entry.source === "live" ? "LIVE" : timestamp.slice(11, 19);
    if (entry.source === "live") {
      frame.classList.add("live");
      $(".frame-note", frame).textContent = `No recording at ${timestamp.slice(11, 19)}. Showing the live view.`;
    }
  }

  async function loadFrame(boundary, refresh = false) {
    const cameraId = previewCamera.value;
    const timestamp = boundaryTimestamps()[boundary];
    clearFrame(boundary);
    const frame = frameElement(boundary);
    const label = boundary === "start" ? "Start" : "End";
    $(".frame-time", frame).textContent = timestamp ? timestamp.slice(11, 19) : "";
    if (!cameraId) return;
    if (!timestamp) {
      $(".frame-note", frame).textContent = `${label} frame needs a valid ${label.toLowerCase()} time`;
      return;
    }
    const key = `${cameraId}|${timestamp}`;
    if (refresh && frameCache.has(key)) {
      URL.revokeObjectURL(frameCache.get(key).url);
      frameCache.delete(key);
    }
    if (frameCache.has(key)) {
      showFrame(boundary, frameCache.get(key), timestamp);
      return;
    }
    const controller = new AbortController();
    frameControllers[boundary] = controller;
    frame.classList.add("loading");
    try {
      const response = await checkedFetch(
        `/api/thumbnails/${encodeURIComponent(cameraId)}?timestamp=${encodeURIComponent(timestamp)}`,
        { headers: { Accept: "image/jpeg" }, signal: controller.signal },
      );
      if (!response.ok) throw new Error(await response.text());
      const entry = { url: URL.createObjectURL(await response.blob()), source: response.headers.get("X-Chronoclip-Thumbnail-Source") };
      if (frameControllers[boundary] !== controller) {
        URL.revokeObjectURL(entry.url);
        return;
      }
      if (entry.source === "live") {
        // Live fallbacks change over time, so show this one without caching it.
        showFrame(boundary, { ...entry }, timestamp);
        $("img", frame).dataset.cached = "";
      } else {
        frameCache.set(key, entry);
        showFrame(boundary, entry, timestamp);
        evictFrames();
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      if (frameControllers[boundary] !== controller) return;
      const reason = error instanceof Error && error.message ? error.message : "Preview unavailable";
      $(".frame-note", frame).textContent = `${label} frame unavailable. ${reason} You can still export.`;
    } finally {
      if (frameControllers[boundary] === controller) {
        frameControllers[boundary] = null;
        frame.classList.remove("loading");
      }
    }
  }

  // Keep a bounded cache and release the image URLs it drops.
  function evictFrames() {
    const shown = new Set($$("img", viewer).map((image) => image.src));
    for (const [key, entry] of frameCache) {
      if (frameCache.size <= 24) break;
      if (shown.has(entry.url)) continue;
      URL.revokeObjectURL(entry.url);
      frameCache.delete(key);
    }
  }

  function loadFrames(refresh = false) {
    framesActivated = true;
    viewer.dataset.loaded = String(Boolean(previewCamera.value));
    for (const boundary of ["start", "end"]) {
      clearTimeout(frameTimers[boundary]);
      frameDirty[boundary] = false;
      void loadFrame(boundary, refresh);
    }
  }

  function markFramesDirty(boundaries) {
    if (!framesActivated) return;
    for (const boundary of boundaries) frameDirty[boundary] = true;
  }

  function refreshDirtyFrames() {
    for (const boundary of ["start", "end"]) {
      if (!frameDirty[boundary]) continue;
      frameDirty[boundary] = false;
      clearTimeout(frameTimers[boundary]);
      frameTimers[boundary] = setTimeout(() => loadFrame(boundary), frameDebounceMilliseconds);
    }
  }

  function setSplit(value) {
    compareRange.value = String(value);
    viewer.style.setProperty("--split", `${value}%`);
    compareRange.setAttribute("aria-valuetext", `${value}% start frame, ${100 - value}% end frame`);
  }

  // Moving the divider only changes which part of each frame is visible.
  compareRange.addEventListener("input", () => setSplit(Number(compareRange.value)));
  compareRange.addEventListener("dblclick", () => setSplit(50));
  compareRange.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      setSplit(50);
    }
  });

  function setExpanded(expanded) {
    stage.classList.toggle("expanded", expanded);
    const button = $("#expand-viewer");
    button.setAttribute("aria-pressed", String(expanded));
    button.setAttribute("aria-label", expanded ? "Exit expanded view" : "Expand viewer");
  }

  $("#expand-viewer").addEventListener("click", () => setExpanded(!stage.classList.contains("expanded")));
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (stage.classList.contains("expanded")) {
      setExpanded(false);
      $("#expand-viewer").focus();
    } else if (phoneQuery.matches && form.dataset.sidebar === "open") {
      setSidebar(false);
    }
  });

  for (const input of $$('input[name="preview_mode"]', form)) {
    input.addEventListener("change", () => {
      viewer.dataset.mode = input.value;
    });
  }
  loadFramesButton.addEventListener("click", () => loadFrames(true));
  refreshFramesButton.addEventListener("click", () => loadFrames(true));
  previewCamera.addEventListener("change", () => {
    if (framesActivated) loadFrames();
  });

  // ---------- Create: field events ----------
  function boundariesForField(target) {
    if (target === startDate || target === startTime) return ["start"];
    if (target === endDate || target === endTime) return ["end"];
    if (target === dayInput || target.name === "range_mode") return ["start", "end"];
    return [];
  }

  form.addEventListener("input", (event) => {
    const target = event.target;
    if ([startDate, startTime, endDate, endTime].includes(target)) syncExactValues();
    if (boundariesForField(target).length) {
      markFramesDirty(boundariesForField(target));
      syncRulerFromFields();
    }
  });

  form.addEventListener("change", (event) => {
    const target = event.target;
    if (target.name === "camera_ids") updateSelection();
    if (target.name === "speed") updateEstimate();
    if (target.name === "range_mode") {
      if (target.value === "exact" && dayInput.value && startDate.value !== dayInput.value && !startValue.dataset.edited) {
        startDate.value = endDate.value = dayInput.value;
        syncExactValues();
      }
      updateRangeMode();
      markFramesDirty(["start", "end"]);
      refreshDirtyFrames();
    }
    if ([startDate, startTime, endDate, endTime].includes(target)) startValue.dataset.edited = "true";
    if (boundariesForField(target).length) {
      syncExactValues();
      syncRulerFromFields();
      scheduleSummary();
    }
  });

  form.addEventListener("focusout", (event) => {
    if (!boundariesForField(event.target).length) return;
    setTimeout(() => {
      if (!form.contains(document.activeElement) || !boundariesForField(document.activeElement).length) refreshDirtyFrames();
    }, 0);
  });

  // ---------- Exports: player ----------
  const jobsList = $("#jobs-list");
  const olderExports = $("#older-exports");
  const olderList = $("#older-exports-list");
  const filters = $("#history-filters");
  let selectedPlayId = null;
  let archivePage = "1";

  olderExports.addEventListener("toggle", () => {
    if (olderExports.open) refreshList("#older-exports-list");
    else staleLists.delete("#older-exports-list");
  });

  olderList.addEventListener("click", (event) => {
    const button = event.target.closest("[data-archive-page]");
    if (!button) return;
    archivePage = button.dataset.archivePage;
    refreshList("#older-exports-list");
  });

  document.body.addEventListener("htmx:configRequest", (event) => {
    if (event.detail.elt === jobsList && selectedPlayId?.startsWith("file:")) {
      event.detail.parameters.selected_file = selectedPlayId.slice(5);
    }
    if (event.detail.elt === olderList) event.detail.parameters.page = archivePage;
  });

  function markSelectedRow() {
    for (const row of $$(".history-row", $("#view-exports"))) {
      const selected = row.dataset.playId === selectedPlayId;
      row.classList.toggle("selected", selected);
      if (selected) row.setAttribute("aria-current", "true");
      else row.removeAttribute("aria-current");
    }
  }

  function clearPlayer() {
    selectedPlayId = null;
    videoPlayer.pause();
    videoPlayer.removeAttribute("src");
    videoPlayer.load();
    videoPlayer.hidden = true;
    $("#player-empty").hidden = false;
    $("#player-title").textContent = "No export selected";
    $("#player-meta").textContent = "";
    $("#player-actions").hidden = true;
    $("#player-file-row").hidden = true;
    markSelectedRow();
  }

  function selectExport(button, { autoplay }) {
    const { playId, videoUrl } = button.dataset;
    if (playId !== selectedPlayId) {
      selectedPlayId = playId;
      videoPlayer.src = videoUrl;
    }
    videoPlayer.hidden = false;
    $("#player-empty").hidden = true;
    $("#player-title").textContent = button.dataset.title;
    $("#player-meta").textContent = button.dataset.meta;
    $("#player-save").href = button.dataset.downloadUrl;
    $("#player-delete").dataset.deleteUrl = button.dataset.deleteUrl;
    $("#player-delete").dataset.file = button.dataset.file;
    $("#player-file").textContent = button.dataset.file;
    $("#player-size").textContent = button.dataset.size;
    $("#player-actions").hidden = false;
    $("#player-file-row").hidden = false;
    markSelectedRow();
    if (autoplay) {
      if (phoneQuery.matches) $("#player").scrollIntoView({ behavior: "smooth", block: "start" });
      void videoPlayer.play().catch(() => {
        // Native controls remain available when autoplay is unavailable.
      });
    }
  }

  // A failed export thumbnail falls back to the film icon underneath it.
  document.addEventListener("error", (event) => {
    if (event.target.matches?.(".row-thumb img")) event.target.remove();
  }, true);

  // Styled replacement for window.confirm, used by hx-confirm and the player's delete button.
  const confirmDialog = $("#confirm-dialog");
  confirmDialog.addEventListener("close", refreshStaleLists);
  function askConfirm(message, { title = "Are you sure?", danger = false } = {}) {
    $("#confirm-title").textContent = title;
    $("#confirm-message").textContent = message;
    $("#confirm-ok").textContent = danger ? "Delete" : "Continue";
    confirmDialog.returnValue = "";
    confirmDialog.showModal();
    return new Promise((resolve) => {
      confirmDialog.addEventListener("close", () => resolve(confirmDialog.returnValue === "confirm"), { once: true });
    });
  }
  document.body.addEventListener("htmx:confirm", (event) => {
    const { question, verb, elt, issueRequest } = event.detail;
    if (!question) return;
    event.preventDefault();
    const title = elt.closest(".history-row") ? "Delete export?" : "Are you sure?";
    void askConfirm(question, { title, danger: verb === "delete" }).then((ok) => ok && issueRequest(true));
  });

  $("#player-delete").addEventListener("click", async (event) => {
    const { deleteUrl, file } = event.currentTarget.dataset;
    if (!deleteUrl || !(await askConfirm(`Delete ${file}? This cannot be undone.`, { title: "Delete export?", danger: true }))) return;
    window.htmx.ajax("DELETE", deleteUrl, { target: "#notifications", swap: "innerHTML" });
  });

  function updateFilterState() {
    const active = Array.from(new FormData(filters).values()).some(Boolean);
    $("#clear-filters").hidden = !active;
  }
  filters.addEventListener("change", updateFilterState);
  // Enter in a filter field must not submit the form and reload the page.
  filters.addEventListener("submit", (event) => event.preventDefault());
  filters.addEventListener("reset", () => {
    setTimeout(() => {
      updateFilterState();
      refreshList("#jobs-list");
    }, 0);
  });

  // ---------- Daily Automations ----------
  const automationForm = $("#automation-form");
  const automationEditDialog = $("#automation-edit-dialog");

  function updateAutomationSummary() {
    const count = cameraInputs(automationForm).filter((input) => input.checked).length;
    const multiplier = speedMultiplier(automationForm);
    const daytime = $('input[name="window_mode"]:checked', automationForm).value === "daytime";
    const windowInputs = $$("#window-fields input");
    $("#window-fields").hidden = !daytime;
    for (const input of windowInputs) input.disabled = !daytime;
    const [from, to] = windowInputs.map((input) => timeToMinutes(input.value));
    const seconds = daytime ? Math.max(to - from, 0) * 60 : 86400;
    $("#automation-selection-count").textContent = `${count} selected`;
    $("#automation-summary span").textContent = count && multiplier
      ? `${count} MP4${count === 1 ? "" : "s"} per day · About ${formatDuration(seconds / multiplier, { short: true })} each`
      : "Select at least one camera";
  }
  automationForm.addEventListener("change", updateAutomationSummary);
  automationForm.addEventListener("reset", () => setTimeout(updateAutomationSummary, 0));
  $("#longterm-list").addEventListener("focusout", () => setTimeout(refreshStaleLists, 0));
  $("#jump-to-automation-form").addEventListener("click", () => {
    $("#view-automations .automation-form-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    $("#automation-name").focus({ preventScroll: true });
  });

  // ---------- Shared events ----------
  document.addEventListener("click", (event) => {
    if (event.target.closest(".dismiss-toast")) {
      event.target.closest(".toast")?.remove();
      return;
    }
    const playButton = event.target.closest(".play-button[data-video-url]");
    if (playButton) {
      if (currentView !== "exports") location.hash = "exports";
      selectExport(playButton, { autoplay: true });
      return;
    }
    const row = event.target.closest(".history-row.status-completed");
    if (row && !event.target.closest("button, a, summary")) {
      const button = $(".play-button", row);
      if (button) selectExport(button, { autoplay: false });
    }
    const menu = $(".account-menu[open]");
    if (menu && !menu.contains(event.target)) menu.open = false;
  });

  $("#server-info-button")?.addEventListener("click", () => $("#server-info-dialog").showModal());

  // Keep cameras that are still available selected after a refresh, even if one refresh fails in between.
  const savedCameraSelections = new Map();
  document.body.addEventListener("htmx:beforeSwap", (event) => {
    const { target } = event.detail;
    const inputs = target.matches("#camera-picker, #automation-camera-picker") ? cameraInputs(target) : [];
    if (inputs.length) {
      savedCameraSelections.set(target, new Set(inputs.filter((input) => input.checked).map((input) => input.value)));
    }
  });

  document.body.addEventListener("htmx:afterSwap", (event) => {
    const target = event.detail.target;
    const savedCameras = savedCameraSelections.get(target);
    if (savedCameras) for (const input of cameraInputs(target)) input.checked = savedCameras.has(input.value);
    if (target?.id === "camera-picker") {
      automationCamerasLoaded = false;
      observeThumbnails(target);
      updateSelection();
    }
    if (target?.id === "automation-camera-picker") {
      automationCamerasLoaded = event.detail.xhr.status === 200;
      observeThumbnails(target);
      updateAutomationSummary();
    }
    if (target === jobsList) {
      // Swapping the options makes the browser select a camera nobody chose, so restore the server's answer.
      $("#filter-camera").value = $(".history", target)?.dataset.camera ?? "";
      updateFilterState();
    }
    if (target === jobsList && selectedPlayId) {
      const playable = JSON.parse($(".history", target)?.dataset.playable || "[]");
      // A selection made after a request started may not have been checked by the server.
      const checkedFile = event.detail.requestConfig.parameters.selected_file;
      if ((!selectedPlayId.startsWith("file:") || checkedFile === selectedPlayId.slice(5)) &&
          !playable.includes(selectedPlayId)) clearPlayer();
    }
    if (target === olderList && event.detail.requestConfig.parameters.page === archivePage) {
      archivePage = $("[data-archive-current-page]", target)?.dataset.archiveCurrentPage ?? archivePage;
    }
    if ((target === jobsList || target === olderList) && selectedPlayId) {
      const button = $$(".play-button", target).find((item) => item.dataset.playId === selectedPlayId);
      if (button) selectExport(button, { autoplay: false });
      else markSelectedRow();
    }
    if (target?.id === "activity") announceFinished(target);
    if (target === notifications) dismissLater($(".toast", target));
    if (target?.id === "automation-edit-content") automationEditDialog.showModal();
    const storageStatus = $("#host-storage-status", target);
    if (storageStatus) {
      storageLow = storageStatus.dataset.storageLow === "true";
      renderConnectedState();
    }
  });

  document.body.addEventListener("htmx:afterRequest", (event) => {
    const element = event.detail.elt;
    if (!event.detail.successful) return;
    if (element?.matches?.(".build-form")) document.activeElement?.blur();
    if (element?.closest?.("#automation-edit-form")) automationEditDialog.close();
    if (element === automationForm || element?.id === "longterm-form") element.reset();
  });

  // ---------- Start ----------
  if (window.innerWidth < 1100) setSidebar(false, { returnFocus: false });
  updateRangeMode();
  syncExactValues();
  syncRulerFromFields();
  setSplit(50);
  updateSelection();
  updateAutomationSummary();
  void loadSummary();
  showView(location.hash.slice(1), { focus: false });

  document.addEventListener("DOMContentLoaded", () => {
    interfaceReady = true;
    for (const selector of Array.from(staleLists)) refreshList(selector);
    if (currentView === "automations") refreshList("#automation-camera-picker");
    refreshList("#jobs-list");
    refreshList("#automations-list");
    refreshList("#longterm-list");
    connectEvents();
  });
})();
