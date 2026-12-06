(() => {
  "use strict";

  function openTelegramShare(url, text) {
    const shareHref = `https://t.me/share/url?url=${encodeURIComponent(url)}&text=${encodeURIComponent(text)}`;
    if (window.Telegram?.WebApp?.openTelegramLink) {
      window.Telegram.WebApp.openTelegramLink(shareHref);
    } else {
      window.open(shareHref, "_blank", "noopener");
    }
  }

  function decodeQuotedPrintableUtf8(str) {
    const cleaned = str.replace(/=\r?\n/g, "");
    const bytes = [];
    for (let i = 0; i < cleaned.length; i += 1) {
      if (cleaned[i] === "=" && /^[0-9A-Fa-f]{2}$/.test(cleaned.slice(i + 1, i + 3))) {
        bytes.push(parseInt(cleaned.slice(i + 1, i + 3), 16));
        i += 2;
      } else {
        const encoded = new TextEncoder().encode(cleaned[i]);
        encoded.forEach((b) => bytes.push(b));
      }
    }
    return new TextDecoder("utf-8", { fatal: false }).decode(new Uint8Array(bytes));
  }

  function parseVCard(text) {
    const unfolded = text.replace(/=\r?\n/g, "=").replace(/\r?\n[ \t]/g, "");
    const blocks = unfolded.split(/BEGIN:VCARD/i).slice(1);
    const contacts = [];
    for (const block of blocks) {
      const lines = block.split(/\r?\n/);
      let name = "";
      let phone = "";
      for (const line of lines) {
        const colonIdx = line.indexOf(":");
        if (colonIdx === -1) continue;
        const prop = line.slice(0, colonIdx).toUpperCase();
        let val = line.slice(colonIdx + 1).trim();
        if (!val) continue;
        if (prop.includes("QUOTED-PRINTABLE")) val = decodeQuotedPrintableUtf8(val);
        if (prop === "FN" || prop.startsWith("FN;")) name = val;
        else if (!name && (prop === "N" || prop.startsWith("N;"))) {
          name = val.split(";").filter(Boolean).reverse().join(" ").trim();
        } else if (!phone && (prop === "TEL" || prop.startsWith("TEL;"))) {
          phone = val;
        }
      }
      if (name && phone) contacts.push({ name: name.slice(0, 80), phone: phone.slice(0, 32) });
    }
    return contacts;
  }

  function pickSupportedMime(candidates) {
    if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") {
      return "";
    }
    for (const m of candidates) {
      if (MediaRecorder.isTypeSupported(m)) return m;
    }
    return "";
  }

  function formatDuration(sec) {
    const m = String(Math.floor(sec / 60)).padStart(2, "0");
    const s = String(sec % 60).padStart(2, "0");
    return `${m}:${s}`;
  }

  function loadTelegramWebAppSdkIfNeeded() {
    const hasTgData =
      window.location.hash.includes("tgWebAppData") ||
      window.location.search.includes("tgWebAppData");
    if (!hasTgData || window.Telegram?.WebApp) {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      let settled = false;
      const done = () => {
        if (!settled) {
          settled = true;
          resolve();
        }
      };
      const timer = setTimeout(done, 2200);
      const script = document.createElement("script");
      script.async = true;
      script.src = "https://telegram.org/js/telegram-web-app.js";
      script.onload = () => {
        clearTimeout(timer);
        done();
      };
      script.onerror = () => {
        clearTimeout(timer);
        done();
      };
      document.head.appendChild(script);
    });
  }

  function createReplyMediaController(state, $, showToast) {
    function stopReplyMediaTracks() {
      if (state.mediaStream) {
        state.mediaStream.getTracks().forEach((t) => t.stop());
        state.mediaStream = null;
      }
      clearInterval(state.recTimerId);
      state.recTimerId = null;
    }

    function switchInAppReplyKind(kind) {
      if (state.mediaRecorder && state.mediaRecorder.state === "recording") {
        state.mediaRecorder.stop();
      }
      stopReplyMediaTracks();
      state.replyKind = kind;
      state.recBlob = null;
      state.recMime = "";
      state.recDuration = 0;

      document.querySelectorAll(".inapp-kind-pick").forEach((b) => {
        b.classList.toggle("active", b.dataset.kind === kind);
      });
      $("inAppTextBox").classList.toggle("hidden", kind !== "text");
      $("inAppVoiceBox").classList.toggle("hidden", kind !== "voice");
      $("inAppVideoBox").classList.toggle("hidden", kind !== "video_circle");
      $("inAppPhotoBox").classList.toggle("hidden", kind !== "photo");
      $("inAppCaptionInput").classList.toggle("hidden", kind === "text");

      $("inAppVoicePreview").classList.add("hidden");
      $("inAppVoiceRecBtn").classList.remove("hidden");
      $("inAppVoiceStopBtn").classList.add("hidden");
      $("inAppVideoLive").classList.remove("hidden");
      $("inAppVideoPreview").classList.add("hidden");
      $("inAppVideoRecBtn").classList.remove("hidden");
      $("inAppVideoStopBtn").classList.add("hidden");
      $("inAppPhotoPreview").classList.add("hidden");
    }

    function openReplyModal(inboxItem) {
      state.replyTargetMomentId = inboxItem.moment_id;
      $("replyModalTitle").textContent = `Поддержать: ${inboxItem.author_name}`;
      $("replyModalSub").textContent = `Состояние: «${inboxItem.mood_label}». Твой отклик сразу прилетит в «Тут тепло».`;
      $("inAppReplyText").value = "";
      $("inAppCaptionInput").value = "";
      switchInAppReplyKind("text");
      $("inAppReplyModal").classList.remove("hidden");
    }

    function closeReplyModal() {
      if (state.mediaRecorder && state.mediaRecorder.state === "recording") {
        state.mediaRecorder.stop();
      }
      stopReplyMediaTracks();
      $("inAppReplyModal").classList.add("hidden");
    }

    async function startInAppVoice() {
      if (!navigator.mediaDevices?.getUserMedia) {
        showToast("Выбери аудиофайл кнопкой ниже");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        state.mediaStream = stream;
        const mime = pickSupportedMime(["audio/mp4", "audio/webm;codecs=opus", "audio/webm", "audio/ogg"]);
        const rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
        const chunks = [];
        state.mediaRecorder = rec;
        state.recStartedAt = Date.now();
        rec.ondataavailable = (ev) => {
          if (ev.data?.size > 0) chunks.push(ev.data);
        };
        rec.onstop = () => {
          const finalMime = rec.mimeType || mime || "audio/mp4";
          state.recBlob = new Blob(chunks, { type: finalMime });
          state.recMime = finalMime.split(";")[0];
          state.recDuration = Math.max(1, Math.round((Date.now() - state.recStartedAt) / 1000));
          $("inAppVoicePreview").src = URL.createObjectURL(state.recBlob);
          $("inAppVoicePreview").classList.remove("hidden");
          $("inAppVoiceStatus").textContent = "Голосовое готово";
          $("inAppVoiceRecBtn").classList.remove("hidden");
          $("inAppVoiceStopBtn").classList.add("hidden");
          stopReplyMediaTracks();
        };
        rec.start(250);
        $("inAppVoiceStatus").textContent = "Идёт запись...";
        $("inAppVoiceRecBtn").classList.add("hidden");
        $("inAppVoiceStopBtn").classList.remove("hidden");
        state.recTimerId = setInterval(() => {
          const sec = Math.floor((Date.now() - state.recStartedAt) / 1000);
          $("inAppVoiceTimer").textContent = formatDuration(sec);
          if (sec >= 120 && rec.state === "recording") rec.stop();
        }, 300);
      } catch (_e) {
        stopReplyMediaTracks();
        showToast("Нет доступа к микрофону — можно выбрать аудиофайл");
      }
    }

    async function startInAppVideo() {
      if (!navigator.mediaDevices?.getUserMedia) {
        showToast("Используй кнопку «Снять / выбрать видео»");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: "user", width: { ideal: 480 }, height: { ideal: 480 } },
          audio: true,
        });
        state.mediaStream = stream;
        $("inAppVideoLive").srcObject = stream;
        $("inAppVideoLive").classList.remove("hidden");
        $("inAppVideoPreview").classList.add("hidden");
        const mime = pickSupportedMime(["video/mp4", "video/webm;codecs=vp8,opus", "video/webm"]);
        const rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
        const chunks = [];
        state.mediaRecorder = rec;
        state.recStartedAt = Date.now();
        rec.ondataavailable = (ev) => {
          if (ev.data?.size > 0) chunks.push(ev.data);
        };
        rec.onstop = () => {
          const finalMime = rec.mimeType || mime || "video/mp4";
          state.recBlob = new Blob(chunks, { type: finalMime });
          state.recMime = finalMime.split(";")[0];
          state.recDuration = Math.max(1, Math.round((Date.now() - state.recStartedAt) / 1000));
          $("inAppVideoLive").srcObject = null;
          $("inAppVideoLive").classList.add("hidden");
          $("inAppVideoPreview").src = URL.createObjectURL(state.recBlob);
          $("inAppVideoPreview").classList.remove("hidden");
          $("inAppVideoStatus").textContent = "Кружочек готов!";
          $("inAppVideoRecBtn").classList.remove("hidden");
          $("inAppVideoStopBtn").classList.add("hidden");
          stopReplyMediaTracks();
        };
        rec.start(250);
        $("inAppVideoStatus").textContent = "Идёт запись...";
        $("inAppVideoRecBtn").classList.add("hidden");
        $("inAppVideoStopBtn").classList.remove("hidden");
        state.recTimerId = setInterval(() => {
          const sec = Math.floor((Date.now() - state.recStartedAt) / 1000);
          $("inAppVideoTimer").textContent = formatDuration(sec);
          if (sec >= 30 && rec.state === "recording") rec.stop();
        }, 300);
      } catch (_e) {
        stopReplyMediaTracks();
        showToast("Нет доступа к камере — выбери видео снизу");
      }
    }

    return {
      switchInAppReplyKind,
      openReplyModal,
      closeReplyModal,
      startInAppVoice,
      startInAppVideo,
    };
  }

  window.RyadomHelpers = {
    openTelegramShare,
    parseVCard,
    loadTelegramWebAppSdkIfNeeded,
    createReplyMediaController,
  };
})();
