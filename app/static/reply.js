(() => {
  "use strict";

  const pathParts = window.location.pathname.split("/").filter(Boolean);
  const shareToken = pathParts[pathParts.length - 1] || "";

  const state = {
    kind: "text",
    recordedBlob: null,
    recordedMime: "",
    durationSec: 0,
    mediaRecorder: null,
    stream: null,
    timerId: null,
    startedAt: 0,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 3000);
  }

  function formatDuration(sec) {
    const m = String(Math.floor(sec / 60)).padStart(2, "0");
    const s = String(sec % 60).padStart(2, "0");
    return `${m}:${s}`;
  }

  function pickSupportedMime(candidates) {
    if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") {
      return "";
    }
    for (const mime of candidates) {
      if (MediaRecorder.isTypeSupported(mime)) {
        return mime;
      }
    }
    return "";
  }

  function stopTracks() {
    if (state.stream) {
      state.stream.getTracks().forEach((t) => t.stop());
      state.stream = null;
    }
    clearInterval(state.timerId);
    state.timerId = null;
  }

  function resetMediaSelection() {
    stopTracks();
    state.recordedBlob = null;
    state.recordedMime = "";
    state.durationSec = 0;

    $("voicePreview").classList.add("hidden");
    $("voicePreview").removeAttribute("src");
    $("voiceTimer").textContent = "00:00";
    $("voiceStatus").textContent = "Нажми, чтобы записать голос";
    $("voiceRecordBtn").classList.remove("hidden");
    $("voiceStopBtn").classList.add("hidden");

    $("circleLivePreview").classList.remove("hidden");
    $("circleRecordedPreview").classList.add("hidden");
    $("circleRecordedPreview").removeAttribute("src");
    $("videoTimer").textContent = "00:00";
    $("videoStatus").textContent = "До 30 секунд в кружочке";
    $("videoStartBtn").classList.remove("hidden");
    $("videoStopBtn").classList.add("hidden");

    $("photoPreviewImg").classList.add("hidden");
    $("photoPreviewImg").removeAttribute("src");
  }

  function switchKind(kind) {
    if (state.mediaRecorder && state.mediaRecorder.state === "recording") {
      state.mediaRecorder.stop();
    }
    resetMediaSelection();
    state.kind = kind;

    document.querySelectorAll(".kind-pick").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.kind === kind);
    });

    $("modeTextBox").classList.toggle("hidden", kind !== "text");
    $("modeVoiceBox").classList.toggle("hidden", kind !== "voice");
    $("modeVideoBox").classList.toggle("hidden", kind !== "video_circle");
    $("modePhotoBox").classList.toggle("hidden", kind !== "photo");
    $("captionOptionalBox").classList.toggle("hidden", kind === "text");
  }

  async function startVoiceRecording() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast("Запись в браузере недоступна — выбери аудиофайл ниже");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.stream = stream;
      const mime = pickSupportedMime(["audio/mp4", "audio/webm;codecs=opus", "audio/webm", "audio/ogg"]);
      const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      const chunks = [];
      state.mediaRecorder = recorder;
      state.startedAt = Date.now();

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunks.push(ev.data);
      };
      recorder.onstop = () => {
        const finalMime = recorder.mimeType || mime || "audio/mp4";
        const blob = new Blob(chunks, { type: finalMime });
        state.recordedBlob = blob;
        state.recordedMime = finalMime.split(";")[0];
        state.durationSec = Math.max(1, Math.round((Date.now() - state.startedAt) / 1000));
        $("voicePreview").src = URL.createObjectURL(blob);
        $("voicePreview").classList.remove("hidden");
        $("voiceStatus").textContent = "Голосовое готово к отправке";
        $("voiceRecordBtn").classList.remove("hidden");
        $("voiceRecordBtn").textContent = "🎙️ Перезаписать";
        $("voiceStopBtn").classList.add("hidden");
        stopTracks();
      };

      recorder.start(250);
      $("voiceStatus").textContent = "Идёт запись...";
      $("voiceRecordBtn").classList.add("hidden");
      $("voiceStopBtn").classList.remove("hidden");
      state.timerId = setInterval(() => {
        const sec = Math.floor((Date.now() - state.startedAt) / 1000);
        $("voiceTimer").textContent = formatDuration(sec);
        if (sec >= 120 && recorder.state === "recording") recorder.stop();
      }, 300);
    } catch (_err) {
      stopTracks();
      showToast("Нет доступа к микрофону — можно выбрать файл снизу");
    }
  }

  async function startVideoRecording() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast("Камера в браузере недоступна — нажми кнопку выбора видео ниже");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 480 }, height: { ideal: 480 } },
        audio: true,
      });
      state.stream = stream;
      const liveEl = $("circleLivePreview");
      liveEl.srcObject = stream;
      liveEl.classList.remove("hidden");
      $("circleRecordedPreview").classList.add("hidden");

      const mime = pickSupportedMime(["video/mp4", "video/webm;codecs=vp8,opus", "video/webm"]);
      const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      const chunks = [];
      state.mediaRecorder = recorder;
      state.startedAt = Date.now();

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunks.push(ev.data);
      };
      recorder.onstop = () => {
        const finalMime = recorder.mimeType || mime || "video/mp4";
        const blob = new Blob(chunks, { type: finalMime });
        state.recordedBlob = blob;
        state.recordedMime = finalMime.split(";")[0];
        state.durationSec = Math.max(1, Math.round((Date.now() - state.startedAt) / 1000));
        liveEl.srcObject = null;
        liveEl.classList.add("hidden");
        const recEl = $("circleRecordedPreview");
        recEl.src = URL.createObjectURL(blob);
        recEl.classList.remove("hidden");
        $("videoStatus").textContent = "Кружочек готов!";
        $("videoStartBtn").classList.remove("hidden");
        $("videoStartBtn").textContent = "🎥 Переснять";
        $("videoStopBtn").classList.add("hidden");
        stopTracks();
      };

      recorder.start(250);
      $("videoStatus").textContent = "Идёт запись кружочка...";
      $("videoStartBtn").classList.add("hidden");
      $("videoStopBtn").classList.remove("hidden");
      state.timerId = setInterval(() => {
        const sec = Math.floor((Date.now() - state.startedAt) / 1000);
        $("videoTimer").textContent = formatDuration(sec);
        if (sec >= 30 && recorder.state === "recording") recorder.stop();
      }, 300);
    } catch (_err) {
      stopTracks();
      showToast("Нет доступа к камере — используй кнопку «Снять / выбрать видео»");
    }
  }

  async function loadMoment() {
    try {
      const res = await fetch(`/api/public/moments/${encodeURIComponent(shareToken)}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Не найдено");
      const m = data.moment;
      $("loadingCard").classList.add("hidden");
      $("guestFormSection").classList.remove("hidden");
      $("authorEmoji").textContent = m.author_emoji || "🤍";
      $("authorHeadline").textContent = `${m.author_name} сейчас просит побыть рядом`;
      $("moodBadge").textContent = m.mood_label || "Нужна поддержка";
      if (m.note) {
        $("authorNoteBox").textContent = `«${m.note}»`;
        $("authorNoteBox").classList.remove("hidden");
      }
    } catch (_err) {
      $("loadingCard").classList.add("hidden");
      $("errorCard").classList.remove("hidden");
    }
  }

  function bindEvents() {
    document.querySelectorAll(".kind-pick").forEach((btn) => {
      btn.addEventListener("click", () => switchKind(btn.dataset.kind));
    });

    $("voiceRecordBtn").addEventListener("click", startVoiceRecording);
    $("voiceStopBtn").addEventListener("click", () => {
      if (state.mediaRecorder && state.mediaRecorder.state === "recording") {
        state.mediaRecorder.stop();
      }
    });

    $("voiceFileFallback").addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      state.recordedBlob = file;
      state.recordedMime = file.type || "audio/mp4";
      $("voicePreview").src = URL.createObjectURL(file);
      $("voicePreview").classList.remove("hidden");
      $("voiceStatus").textContent = `Выбран файл: ${file.name}`;
    });

    $("videoStartBtn").addEventListener("click", startVideoRecording);
    $("videoStopBtn").addEventListener("click", () => {
      if (state.mediaRecorder && state.mediaRecorder.state === "recording") {
        state.mediaRecorder.stop();
      }
    });

    $("videoFileFallback").addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      state.recordedBlob = file;
      state.recordedMime = file.type || "video/mp4";
      $("circleLivePreview").classList.add("hidden");
      const recEl = $("circleRecordedPreview");
      recEl.src = URL.createObjectURL(file);
      recEl.classList.remove("hidden");
      $("videoStatus").textContent = "Видео выбрано!";
    });

    $("photoFileInput").addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      state.recordedBlob = file;
      state.recordedMime = file.type || "image/jpeg";
      const img = $("photoPreviewImg");
      img.src = URL.createObjectURL(file);
      img.classList.remove("hidden");
    });

    $("replyForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = $("guestFriendName").value.trim();
      if (!name) {
        showToast("Подпиши, от кого тепло");
        return;
      }

      const fd = new FormData();
      fd.append("friend_name", name);
      fd.append("friend_emoji", $("guestFriendEmoji").value || "🤍");
      fd.append("kind", state.kind);
      fd.append("duration_sec", String(state.durationSec || 0));

      if (state.kind === "text") {
        const text = $("replyTextInput").value.trim();
        if (!text) {
          showToast("Напиши пару тёплых слов");
          return;
        }
        fd.append("text_content", text);
      } else {
        if (!state.recordedBlob) {
          showToast("Сначала запиши или выбери файл");
          return;
        }
        fd.append("text_content", $("replyCaptionInput").value.trim());
        const ext = (state.recordedMime.split("/")[1] || "bin").replace("mpeg", "mp3");
        fd.append("media", state.recordedBlob, `reply.${ext}`);
      }

      const submitBtn = $("submitReplyBtn");
      submitBtn.disabled = true;
      try {
        const res = await fetch(`/api/public/moments/${encodeURIComponent(shareToken)}/replies`, {
          method: "POST",
          body: fd,
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(data.detail || "Не удалось отправить");
        }
        $("guestFormSection").classList.add("hidden");
        $("sentSuccessCard").classList.remove("hidden");
        resetMediaSelection();
      } catch (err) {
        showToast(err.message);
      } finally {
        submitBtn.disabled = false;
      }
    });

    $("sendAnotherBtn").addEventListener("click", () => {
      $("sentSuccessCard").classList.add("hidden");
      $("guestFormSection").classList.remove("hidden");
      $("replyTextInput").value = "";
      $("replyCaptionInput").value = "";
      switchKind("text");
    });
  }

  bindEvents();
  loadMoment();
})();
