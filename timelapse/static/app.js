(() => {
  "use strict";

  document.body.addEventListener("htmx:beforeSwap", (event) => {
    const status = event.detail.xhr.status;
    if (status >= 400 && status < 600 && event.detail.xhr.responseText) {
      event.detail.shouldSwap = true;
    }
  });

  const form = document.querySelector("#export-form");
  const selectionCount = document.querySelector("#selection-count");
  const fullDayFields = document.querySelector("#full-day-fields");
  const exactFields = document.querySelector("#exact-fields");
  const fullDayStartDate = document.querySelector("#full-day-start-date");
  const fullDayEndDate = document.querySelector("#full-day-end-date");
  const previewButton = document.querySelector("#load-previews");
  const previewGrid = document.querySelector(".preview-grid");
  const previewCamera = document.querySelector("#preview-camera");
  const liveDot = document.querySelector("#live-dot");
  const liveLabel = document.querySelector("#live-label");
  const serverInfoButton = document.querySelector("#server-info-button");
  const serverInfoDialog = document.querySelector("#server-info-dialog");
  const videoPlayerDialog = document.querySelector("#video-player-dialog");
  const automationEditDialog = document.querySelector("#automation-edit-dialog");
  const videoPlayerClose = document.querySelector("#video-player-close");
  const videoPlayerTitle = document.querySelector("#video-player-title");
  const exportVideoPlayer = document.querySelector("#export-video-player");
  const previewTimers = { start: null, end: null };
  const previewControllers = { start: null, end: null };
  const previewDirty = { start: false, end: false };
  const previewCache = new Map();
  const previewDebounceMilliseconds = 350;
  let previewsActivated = false;
  let serverConnected = false;
  let storageLow = false;

  function renderConnectedState() {
    if (!serverConnected) return;
    liveDot?.classList.toggle("online", !storageLow);
    liveDot?.classList.toggle("storage-low", storageLow);
    liveDot?.classList.remove("offline");
    if (liveLabel) liveLabel.textContent = storageLow ? "Low disk space" : "Server connected";
  }

  function updateStorageState(container) {
    const storageStatus = container?.querySelector?.("#host-storage-status");
    if (!storageStatus) return;
    storageLow = storageStatus.dataset.storageLow === "true";
    renderConnectedState();
  }

  function selectedCameras() {
    return Array.from(form?.querySelectorAll('input[name="camera_ids"]:checked') ?? []);
  }

  function updateSelectionCount() {
    const count = selectedCameras().length;
    if (selectionCount) {
      selectionCount.textContent = `${count} selected`;
    }
  }

  function updatePreviewCameraOptions() {
    if (!previewCamera) return;
    const cameras = selectedCameras();
    const previousCameraId = previewCamera.value;
    previewCamera.replaceChildren();
    previewButton.disabled = previewCamera.disabled = !cameras.length;
    if (!cameras.length) {
      previewCamera.append(new Option("Select a camera", ""));
    }
    for (const camera of cameras) {
      previewCamera.append(new Option(camera.dataset.cameraName || camera.value, camera.value));
    }
    if (cameras.some((camera) => camera.value === previousCameraId)) {
      previewCamera.value = previousCameraId;
    }
    if (previewsActivated && previewCamera.value !== previousCameraId) {
      loadPreviews();
    }
  }

  function updateRangeMode() {
    const mode = form?.querySelector('input[name="range_mode"]:checked')?.value;
    if (fullDayFields && exactFields) {
      fullDayFields.hidden = mode !== "full-day";
      exactFields.hidden = mode !== "exact";
    }
  }

  function updateFullDayEnd() {
    if (!fullDayStartDate.value) {
      fullDayEndDate.value = "";
      return;
    }
    const [year, month, day] = fullDayStartDate.value.split("-").map(Number);
    const end = new Date(Date.UTC(year, month - 1, day + 1));
    fullDayEndDate.value = end.toISOString().slice(0, 10);
  }

  function boundaryTimestamps() {
    const mode = form?.querySelector('input[name="range_mode"]:checked')?.value;
    if (mode === "exact") {
      return {
        start: form?.querySelector('input[name="start"]')?.value,
        end: form?.querySelector('input[name="end"]')?.value,
      };
    }
    // Keep server wall times independent of the browser's timezone.
    return {
      start: fullDayStartDate.value && `${fullDayStartDate.value}T00:00:00`,
      end: fullDayEndDate.value && `${fullDayEndDate.value}T00:00:00`,
    };
  }

  function showPreviewImage(card, blob, source, timestamp) {
    const frame = card.querySelector(".preview-frame");
    const caption = card.querySelector("figcaption span");
    const image = document.createElement("img");
    image.alt = `${card.dataset.boundary} camera preview`;
    image.src = URL.createObjectURL(blob);
    frame.replaceChildren(image);
    caption.textContent = source === "live" ? "Live fallback" : timestamp.slice(0, 16).replace("T", " ");
  }

  async function loadPreview(card, cameraId, timestamp, controller) {
    const frame = card.querySelector(".preview-frame");
    const boundary = card.dataset.boundary;
    const cacheKey = `${cameraId}|${timestamp}`;
    const cached = previewCache.get(cacheKey);
    if (cached) {
      showPreviewImage(card, cached.blob, cached.source, timestamp);
      if (previewControllers[boundary] === controller) {
        previewControllers[boundary] = null;
      }
      return;
    }
    frame.textContent = "Loading…";
    try {
      const response = await fetch(
        `/api/thumbnails/${encodeURIComponent(cameraId)}?timestamp=${encodeURIComponent(timestamp)}`,
        { headers: { Accept: "image/jpeg" }, signal: controller.signal },
      );
      if (!response.ok) {
        throw new Error(await response.text());
      }
      const blob = await response.blob();
      const source = response.headers.get("X-TimeLapse-Thumbnail-Source");
      if (source !== "live") previewCache.set(cacheKey, { blob, source });
      showPreviewImage(card, blob, source, timestamp);
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") {
        return;
      }
      const message = error instanceof Error ? error.message : "Preview unavailable";
      frame.textContent = message;
    } finally {
      if (previewControllers[boundary] === controller) {
        previewControllers[boundary] = null;
      }
    }
  }

  function loadPreviewBoundary(boundary, refresh = false) {
    const cameraId = previewCamera?.value;
    const timestamps = boundaryTimestamps();
    const card = document.querySelector(`.preview-card[data-boundary="${boundary}"]`);
    const frame = card?.querySelector(".preview-frame");
    if (!card || !frame) return;

    previewControllers[boundary]?.abort();
    previewControllers[boundary] = null;
    const oldImage = frame.querySelector("img");
    if (oldImage) URL.revokeObjectURL(oldImage.src);
    frame.replaceChildren();
    card.querySelector("figcaption span").textContent = "";
    if (!cameraId) return;
    if (!timestamps[boundary]) {
      frame.textContent = "Select a time range";
      return;
    }
    if (refresh) previewCache.delete(`${cameraId}|${timestamps[boundary]}`);

    const controller = new AbortController();
    previewControllers[boundary] = controller;
    void loadPreview(card, cameraId, timestamps[boundary], controller);
  }

  function schedulePreview(boundary) {
    if (!previewsActivated) return;
    clearTimeout(previewTimers[boundary]);
    previewTimers[boundary] = setTimeout(() => {
      previewTimers[boundary] = null;
      loadPreviewBoundary(boundary);
    }, previewDebounceMilliseconds);
  }

  function previewBoundariesForInput(target) {
    if (target.matches('input[name="start"]')) return ["start"];
    if (target.matches('input[name="end"]')) return ["end"];
    if (target.matches('input[name="day"]')) return ["start", "end"];
    return [];
  }

  function markPreviewDirty(target) {
    if (!previewsActivated) return;
    for (const boundary of previewBoundariesForInput(target)) {
      previewDirty[boundary] = true;
    }
  }

  function refreshDirtyPreviews(target) {
    for (const boundary of previewBoundariesForInput(target)) {
      if (!previewDirty[boundary]) continue;
      previewDirty[boundary] = false;
      schedulePreview(boundary);
    }
  }

  function loadPreviews(refresh = false) {
    previewsActivated = true;
    previewGrid.hidden = !previewCamera.value;
    previewButton.textContent = previewGrid.hidden ? "Load frames" : "Refresh frames";
    for (const boundary of ["start", "end"]) {
      clearTimeout(previewTimers[boundary]);
      previewTimers[boundary] = null;
      previewDirty[boundary] = false;
      loadPreviewBoundary(boundary, refresh);
    }
  }

  function resetVideoPlayer() {
    if (!exportVideoPlayer) return;
    exportVideoPlayer.pause();
    exportVideoPlayer.removeAttribute("src");
    exportVideoPlayer.load();
  }

  function closeVideoPlayer() {
    if (videoPlayerDialog?.open) {
      videoPlayerDialog.close();
    } else {
      resetVideoPlayer();
    }
  }

  function openVideoPlayer(button) {
    const videoUrl = button.dataset.videoUrl;
    if (!videoUrl || !videoPlayerDialog || !exportVideoPlayer) return;
    if (videoPlayerTitle) {
      videoPlayerTitle.textContent = button.dataset.videoTitle || "Play export";
    }
    exportVideoPlayer.src = videoUrl;
    videoPlayerDialog.showModal();
    void exportVideoPlayer.play().catch(() => {
      // Native controls remain available when autoplay is unavailable.
    });
  }

  document.addEventListener("change", (event) => {
    if (event.target.matches('input[name="camera_ids"]')) {
      updateSelectionCount();
      updatePreviewCameraOptions();
    }
    if (event.target.matches('input[name="range_mode"]')) {
      updateRangeMode();
      schedulePreview("start");
      schedulePreview("end");
    }
    if (event.target.matches('input[name="day"]')) {
      updateFullDayEnd();
    }
    if (previewBoundariesForInput(event.target).length) {
      markPreviewDirty(event.target);
    }
  });

  document.addEventListener("input", (event) => {
    if (event.target.matches('input[name="day"]')) {
      updateFullDayEnd();
    }
    markPreviewDirty(event.target);
  });

  document.addEventListener("focusout", (event) => {
    const target = event.target;
    if (!previewBoundariesForInput(target).length) return;
    setTimeout(() => {
      if (document.activeElement === target) return;
      refreshDirtyPreviews(target);
    }, 0);
  });

  document.addEventListener("click", (event) => {
    if (event.target.closest(".dismiss-toast")) {
      event.target.closest(".toast")?.remove();
    }
    const playButton = event.target.closest(".play-button[data-video-url]");
    if (playButton && !playButton.disabled) {
      openVideoPlayer(playButton);
    }
  });

  document.body.addEventListener("htmx:afterSwap", (event) => {
    if (event.detail.target?.id === "camera-picker") {
      updateSelectionCount();
      updatePreviewCameraOptions();
    }
    if (event.detail.target?.id === "automation-edit-content") {
      automationEditDialog?.showModal();
    }
    updateStorageState(event.detail.target);
  });

  document.body.addEventListener("htmx:afterRequest", (event) => {
    if (event.detail.elt?.closest?.("#automation-edit-form") && event.detail.successful) {
      automationEditDialog?.close();
    }
  });

  previewButton?.addEventListener("click", () => loadPreviews(true));
  previewCamera?.addEventListener("change", () => {
    if (previewsActivated) loadPreviews();
  });
  serverInfoButton?.addEventListener("click", () => serverInfoDialog?.showModal());
  serverInfoDialog?.addEventListener("click", (event) => {
    if (event.target === serverInfoDialog) serverInfoDialog.close();
  });
  videoPlayerClose?.addEventListener("click", closeVideoPlayer);
  videoPlayerDialog?.addEventListener("click", (event) => {
    if (event.target === videoPlayerDialog) closeVideoPlayer();
  });
  videoPlayerDialog?.addEventListener("close", resetVideoPlayer);
  automationEditDialog?.addEventListener("click", (event) => {
    if (event.target === automationEditDialog) automationEditDialog.close();
  });
  updateRangeMode();
  updateFullDayEnd();
  updateSelectionCount();
  updatePreviewCameraOptions();

  const events = new EventSource("/api/events");
  events.addEventListener("open", () => {
    serverConnected = true;
    renderConnectedState();
  });
  events.addEventListener("state", () => {
    if (window.htmx) window.htmx.trigger(document.body, "stateChanged");
  });
  events.addEventListener("error", () => {
    serverConnected = false;
    liveDot?.classList.remove("online");
    liveDot?.classList.remove("storage-low");
    liveDot?.classList.add("offline");
    if (liveLabel) liveLabel.textContent = "Reconnecting";
  });
})();
