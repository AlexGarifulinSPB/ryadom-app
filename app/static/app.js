(() => {
  "use strict";

  const state = {
    user: null,
    freeLimit: 3,
    friends: [],
    moments: [],
    lastSentMoment: null,
    inbox: [],
    unseenInbox: 0,
    lastKnownLatestInboxId: 0,
    replies: [],
    selectedOrbit: 2,
    selectedFriendIds: [],
    selectedMood: "hug",
    selectedEmoji: "🤍",
    activeTab: "home",
    capsuleFilter: "",
    pendingInviteCode: "",
    authConfig: { telegram_enabled: false, telegram_bot_username: null },
    pollTimer: null,
    replyTargetMomentId: null,
    replyKind: "text",
    recBlob: null,
    recMime: "",
    recDuration: 0,
    mediaRecorder: null,
    mediaStream: null,
    recTimerId: null,
    recStartedAt: 0,
  };

  const ORBIT_TITLES = {
    1: "Самые родные",
    2: "Самые родные и близкие",
    3: "Весь тёплый круг",
  };

  const KIND_LABELS = {
    text: "💬 Слова",
    voice: "🎙️ Голос",
    video_circle: "🎥 Кружочек",
    photo: "🖼️ Открытка",
  };

  const $ = (id) => document.getElementById(id);
  const {
    openTelegramShare,
    parseVCard,
    loadTelegramWebAppSdkIfNeeded,
    createReplyMediaController,
  } = window.RyadomHelpers;

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  const {
    switchInAppReplyKind,
    openReplyModal,
    closeReplyModal,
    startInAppVoice,
    startInAppVideo,
  } = createReplyMediaController(state, $, showToast);

  async function api(url, options = {}) {
    const isUpload = options.body instanceof FormData;
    const timeoutMs = options.timeoutMs || (isUpload ? 45000 : 8000);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    let res;
    try {
      res = await fetch(url, {
        credentials: "same-origin",
        signal: controller.signal,
        headers: {
          ...(options.body && !isUpload ? { "Content-Type": "application/json" } : {}),
          ...(options.headers || {}),
        },
        ...options,
      });
    } catch (netErr) {
      clearTimeout(timer);
      const err = new Error(
        netErr?.name === "AbortError"
          ? "Медленное соединение — попробуй ещё раз"
          : "Нет связи с сервером — проверь интернет или VPN"
      );
      err.status = 0;
      throw err;
    }
    clearTimeout(timer);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(
        typeof data.detail === "string"
          ? data.detail
          : data.detail?.message || "Ошибка запроса"
      );
      err.status = res.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  function applyTheme(theme) {
    const isIvory = theme === "ivory";
    document.body.classList.toggle("theme-ivory", isIvory);
    localStorage.setItem("ryadom_theme", isIvory ? "ivory" : "obsidian");
    const btn = $("toggleThemeBtn");
    if (btn) {
      btn.textContent = isIvory ? "Тема: Тёплая слоновая кость" : "Тема: Тёплый обсидиан";
    }
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) {
      metaTheme.setAttribute("content", isIvory ? "#FBF7F1" : "#0E0D0C");
    }
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    $("tabHome").classList.toggle("hidden", tabName !== "home");
    $("tabInbox").classList.toggle("hidden", tabName !== "inbox");
    $("tabCapsule").classList.toggle("hidden", tabName !== "capsule");
    $("tabCircle").classList.toggle("hidden", tabName !== "circle");
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    if (tabName === "capsule") {
      loadCapsule().catch(() => {});
    } else if (tabName === "inbox") {
      loadInbox(true).catch(() => {});
    }
  }

  function renderHeader() {
    if (!state.user) {
      $("headerTitle").textContent = "Рядом";
      $("headerSub").textContent = "Тёплый круг без лишних слов";
      $("planBadgeBtn").classList.add("hidden");
      $("logoutTopBtn").classList.add("hidden");
      return;
    }
    $("planBadgeBtn").classList.remove("hidden");
    $("logoutTopBtn").classList.remove("hidden");
    $("headerTitle").textContent = `${state.user.name} · Рядом`;
    $("headerSub").textContent = state.user.login_hint
      ? `Аккаунт: ${state.user.login_hint}`
      : state.user.telegram_username
        ? `Telegram: @${state.user.telegram_username}`
        : "Тёплый круг внутри приложения";
    $("centerEmoji").textContent = state.user.avatar_emoji || "🤍";
    $("centerName").textContent = state.user.name.slice(0, 10);

    const inviteUrl = state.user.invite_path
      ? `${window.location.origin}${state.user.invite_path}`
      : window.location.origin;
    $("myInviteUrlBox").textContent = inviteUrl;
    $("myInviteUrlBox").dataset.inviteUrl = inviteUrl;

    const badge = $("planBadgeBtn");
    const paywallBtn = $("openPaywallBtn");
    if (state.user.plan === "plus") {
      badge.textContent = "Plus · ∞";
      $("circleLimitInfo").textContent = `В друзьях: ${state.friends.length} (безлимит Plus)`;
      paywallBtn?.classList.remove("hidden");
    } else if (!state.freeLimit || state.freeLimit <= 0) {
      badge.textContent = `В кругу: ${state.friends.length}`;
      $("circleLimitInfo").textContent = `В друзьях: ${state.friends.length} · без ограничений`;
      paywallBtn?.classList.add("hidden");
    } else {
      badge.textContent = `Free · ${state.friends.length}/${state.freeLimit}`;
      $("circleLimitInfo").textContent = `Бесплатный круг: ${state.friends.length} из ${state.freeLimit} близких`;
      paywallBtn?.classList.remove("hidden");
    }
  }

  function isFriendTargeted(friend) {
    if (state.selectedFriendIds.length > 0) {
      return state.selectedFriendIds.includes(friend.id);
    }
    return friend.orbit <= state.selectedOrbit;
  }

  function renderOrbitMap() {
    const layer = $("orbitNodesLayer");
    layer.innerHTML = "";

    const customMode = state.selectedFriendIds.length > 0;
    document.querySelectorAll(".orbit-ring").forEach((ring) => {
      const o = Number(ring.dataset.orbit);
      ring.classList.toggle("active", !customMode && o === state.selectedOrbit);
    });
    document.querySelectorAll(".orbit-select").forEach((btn) => {
      const o = Number(btn.dataset.orbit);
      btn.classList.toggle("active", !customMode && o === state.selectedOrbit);
    });

    const targetFriends = state.friends.filter(isFriendTargeted);
    const appFriendsCount = targetFriends.filter((f) => f.is_app_user).length;
    if (customMode) {
      const names = targetFriends.map((f) => f.name).join(", ");
      $("orbitSummary").textContent = `Выбрано лично (${targetFriends.length}): ${names}`;
    } else if (targetFriends.length > 0) {
      $("orbitSummary").textContent = `В приложении получат (${appFriendsCount}/${targetFriends.length}): ${ORBIT_TITLES[state.selectedOrbit]}`;
    } else {
      $("orbitSummary").textContent = "Пока в круге никого нет — пригласи друзей во вкладке «Друзья»";
    }

    const byOrbit = { 1: [], 2: [], 3: [] };
    state.friends.forEach((f) => {
      (byOrbit[f.orbit] || byOrbit[2]).push(f);
    });

    const radiiPct = { 1: 25, 2: 37, 3: 48 };
    const startAngles = { 1: -90, 2: -45, 3: -15 };

    [1, 2, 3].forEach((orbit) => {
      const group = byOrbit[orbit];
      const radius = radiiPct[orbit];
      group.forEach((friend, idx) => {
        const angleDeg = startAngles[orbit] + (360 / Math.max(group.length, 1)) * idx;
        const rad = (angleDeg * Math.PI) / 180;
        const left = 50 + radius * Math.cos(rad);
        const top = 50 + radius * Math.sin(rad);

        const node = document.createElement("button");
        node.type = "button";
        const labelAbove = top < 40;
        node.className =
          "friend-node" +
          (isFriendTargeted(friend) ? " in-target" : "") +
          (labelAbove ? " label-above" : "");
        node.style.left = `${left.toFixed(2)}%`;
        node.style.top = `${top.toFixed(2)}%`;
        node.title = `${friend.name} (${friend.relation})`;

        const avatar = document.createElement("div");
        avatar.className = "friend-node-avatar";
        avatar.textContent = friend.avatar_emoji || "✨";

        const label = document.createElement("div");
        label.className = "friend-node-name";
        label.textContent = friend.name;

        node.appendChild(avatar);
        node.appendChild(label);
        node.addEventListener("click", () => {
          const pos = state.selectedFriendIds.indexOf(friend.id);
          if (pos >= 0) {
            state.selectedFriendIds.splice(pos, 1);
          } else {
            state.selectedFriendIds.push(friend.id);
          }
          renderOrbitMap();
        });
        layer.appendChild(node);
      });
    });
  }

  function renderActiveMoment() {
    const card = $("activeMomentCard");
    const latest = state.lastSentMoment || state.moments[0];
    if (!latest) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    $("activeMomentRepliesCount").textContent = `Ответов: ${latest.replies_count || 0}`;

    const deliveredCount = latest.delivered_count ?? 0;
    const names = latest.delivered_to?.length ? latest.delivered_to.join(", ") : "";
    if (deliveredCount > 0) {
      $("activeMomentHeadline").textContent = "Сигнал улетел внутри приложения";
      $("activeMomentDesc").textContent = names
        ? `Состояние «${latest.mood_label}» доставлено в приложение: ${names}. Как только друзья ответят — тепло появится во вкладке «Тут тепло».`
        : `Состояние «${latest.mood_label}» доставлено ${deliveredCount} близким внутри приложения.`;
      $("noFriendsHintBox").classList.add("hidden");
    } else {
      $("activeMomentHeadline").textContent = "В выбранном круге пока нет зарегистрированных друзей";
      $("activeMomentDesc").textContent = "Пригласи близких зарегистрироваться один раз по твоей ссылке во вкладке «Друзья» — тогда сигналы будут прилетать им прямо в приложение.";
      $("noFriendsHintBox").classList.remove("hidden");
    }
  }

  function renderInboxBadge() {
    const b = $("inboxBadge");
    if (state.unseenInbox > 0) {
      b.textContent = String(state.unseenInbox);
      b.classList.remove("hidden");
    } else {
      b.classList.add("hidden");
    }
  }

  function renderInbox() {
    const list = $("inboxList");
    list.innerHTML = "";
    if (!state.inbox.length) {
      const empty = document.createElement("div");
      empty.className = "card";
      empty.innerHTML = `<div class="muted">Сейчас у твоих друзей всё спокойно. Когда кому-то из твоего круга станет непросто и он нажмёт кнопку — его сигнал сразу появится здесь.</div>`;
      list.appendChild(empty);
      return;
    }

    state.inbox.forEach((item) => {
      const card = document.createElement("article");
      card.className = "reply-card";
      if (!item.replied_at) {
        card.style.borderColor = "var(--accent)";
      }

      const head = document.createElement("div");
      head.className = "reply-head";

      const author = document.createElement("div");
      author.className = "reply-author";
      const av = document.createElement("div");
      av.className = "avatar-chip";
      av.textContent = item.author_emoji || "🤍";
      const col = document.createElement("div");
      const nEl = document.createElement("div");
      nEl.textContent = `${item.author_name} просит побыть рядом`;
      const dEl = document.createElement("div");
      dEl.className = "muted";
      dEl.style.fontSize = "12px";
      dEl.textContent = (item.created_at || "").replace("T", " ").slice(0, 16);
      col.appendChild(nEl);
      col.appendChild(dEl);
      author.appendChild(av);
      author.appendChild(col);

      const tag = document.createElement("span");
      tag.className = "kind-tag";
      tag.textContent = item.mood_label;

      head.appendChild(author);
      head.appendChild(tag);
      card.appendChild(head);

      if (item.note) {
        const noteBox = document.createElement("div");
        noteBox.className = "card-soft";
        noteBox.style.fontStyle = "italic";
        noteBox.textContent = `«${item.note}»`;
        card.appendChild(noteBox);
      }

      const actionRow = document.createElement("div");
      actionRow.className = "row";
      actionRow.style.justifyContent = "space-between";

      const statusSpan = document.createElement("span");
      statusSpan.className = item.my_replies_count > 0 ? "status-online" : "muted";
      statusSpan.style.fontSize = "13px";
      statusSpan.textContent =
        item.my_replies_count > 0 ? `Ты уже отправил(а) тепло ✓ (${item.my_replies_count})` : "Ждёт твоего отклика";

      const replyBtn = document.createElement("button");
      replyBtn.type = "button";
      replyBtn.className = "btn btn-sm btn-primary";
      replyBtn.textContent = item.my_replies_count > 0 ? "+ Ещё тепло" : "🤍 Поддержать";
      replyBtn.addEventListener("click", () => openReplyModal(item));

      actionRow.appendChild(statusSpan);
      actionRow.appendChild(replyBtn);
      card.appendChild(actionRow);

      list.appendChild(card);
    });
  }

  function buildReplyElement(item) {
    const card = document.createElement("article");
    card.className = "reply-card";

    const head = document.createElement("div");
    head.className = "reply-head";

    const author = document.createElement("div");
    author.className = "reply-author";

    const av = document.createElement("div");
    av.className = "avatar-chip";
    av.textContent = item.friend_emoji || "🤍";

    const nameCol = document.createElement("div");
    const nameEl = document.createElement("div");
    nameEl.textContent = item.friend_name;
    const dateEl = document.createElement("div");
    dateEl.className = "muted";
    dateEl.style.fontSize = "12px";
    dateEl.textContent = (item.created_at || "").replace("T", " ").slice(0, 16);
    nameCol.appendChild(nameEl);
    nameCol.appendChild(dateEl);

    author.appendChild(av);
    author.appendChild(nameCol);

    const tag = document.createElement("span");
    tag.className = "kind-tag";
    tag.textContent = KIND_LABELS[item.kind] || "Тепло";

    head.appendChild(author);
    head.appendChild(tag);
    card.appendChild(head);

    if (item.kind === "voice" && item.media_url) {
      const audio = document.createElement("audio");
      audio.controls = true;
      audio.preload = "metadata";
      audio.src = item.media_url;
      card.appendChild(audio);
    } else if (item.kind === "video_circle" && item.media_url) {
      const wrap = document.createElement("div");
      wrap.className = "video-circle-wrap";
      const video = document.createElement("video");
      video.controls = true;
      video.playsInline = true;
      video.preload = "metadata";
      video.src = item.media_url;
      wrap.appendChild(video);
      card.appendChild(wrap);
    } else if (item.kind === "photo" && item.media_url) {
      const img = document.createElement("img");
      img.className = "photo-preview";
      img.src = item.media_url;
      img.alt = `Открытка от ${item.friend_name}`;
      card.appendChild(img);
    }

    if (item.text_content) {
      const p = document.createElement("div");
      p.style.whiteSpace = "pre-wrap";
      p.textContent = item.text_content;
      card.appendChild(p);
    }

    return card;
  }

  function renderCapsule() {
    const list = $("capsuleList");
    list.innerHTML = "";
    if (!state.replies.length) {
      const empty = document.createElement("div");
      empty.className = "card";
      empty.innerHTML = `<div class="muted">Пока здесь тихо. Когда друзья ответят на твой сигнал внутри приложения — их голоса, кружочки и тёплые слова навсегда останутся здесь.</div>`;
      list.appendChild(empty);
      return;
    }
    state.replies.forEach((item) => list.appendChild(buildReplyElement(item)));
  }

  function renderFriendsList() {
    const list = $("friendsList");
    list.innerHTML = "";
    if (!state.friends.length) {
      const empty = document.createElement("div");
      empty.className = "card-soft muted";
      empty.textContent = "Пока в круге никого нет. Отправь свою ссылку-приглашение близкому человеку выше — после регистрации он появится здесь автоматически.";
      list.appendChild(empty);
      return;
    }
    state.friends.forEach((f) => {
      const box = document.createElement("div");
      box.className = "card-soft";
      box.style.display = "flex";
      box.style.flexDirection = "column";
      box.style.gap = "8px";

      const row = document.createElement("div");
      row.className = "row";
      row.style.justifyContent = "space-between";

      const left = document.createElement("div");
      left.className = "row";

      const av = document.createElement("div");
      av.className = "avatar-chip";
      av.textContent = f.avatar_emoji || "🤍";

      const info = document.createElement("div");
      const title = document.createElement("div");
      title.style.fontWeight = "600";
      title.textContent = f.telegram_username ? `${f.name} (@${f.telegram_username})` : f.name;
      const sub = document.createElement("div");
      sub.style.fontSize = "12.5px";
      sub.className = f.is_app_user ? "status-online" : "muted";
      sub.textContent = f.is_app_user
        ? `В приложении ✓ · ${f.relation}`
        : `Ещё не зарегистрировался · ${f.relation}`;
      info.appendChild(title);
      info.appendChild(sub);

      left.appendChild(av);
      left.appendChild(info);

      const controls = document.createElement("div");
      controls.className = "row";
      controls.style.gap = "6px";

      const orbitSel = document.createElement("select");
      orbitSel.className = "select";
      orbitSel.style.width = "102px";
      orbitSel.style.padding = "6px 8px";
      orbitSel.style.fontSize = "13px";
      [1, 2, 3].forEach((o) => {
        const opt = document.createElement("option");
        opt.value = String(o);
        opt.textContent = `Орбита ${o}`;
        if (f.orbit === o) opt.selected = true;
        orbitSel.appendChild(opt);
      });
      orbitSel.addEventListener("change", async () => {
        try {
          await api(`/api/friends/${f.id}`, {
            method: "PATCH",
            body: JSON.stringify({ orbit: Number(orbitSel.value) }),
          });
          await refreshWorkspace();
          showToast(`${f.name} → Орбита ${orbitSel.value}`);
        } catch (err) {
          showToast(err.message);
        }
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-sm btn-ghost";
      delBtn.textContent = "✕";
      delBtn.title = "Убрать из друзей";
      delBtn.addEventListener("click", async () => {
        try {
          await api(`/api/friends/${f.id}`, { method: "DELETE" });
          await refreshWorkspace();
          showToast(`${f.name} убран(а) из круга`);
        } catch (err) {
          showToast(err.message);
        }
      });

      controls.appendChild(orbitSel);
      controls.appendChild(delBtn);
      row.appendChild(left);
      row.appendChild(controls);
      box.appendChild(row);
      list.appendChild(box);
    });
  }

  function renderContactMatches(matches, rawContactsMap) {
    const box = $("contactMatchesBox");
    box.innerHTML = "";
    if (!matches.length) {
      box.classList.add("hidden");
      showToast("В выбранных контактах не нашлось номеров");
      return;
    }
    box.classList.remove("hidden");

    matches.slice(0, 30).forEach((m) => {
      const row = document.createElement("div");
      row.className = "card-soft row";
      row.style.justifyContent = "space-between";

      const left = document.createElement("div");
      const nameEl = document.createElement("div");
      nameEl.style.fontWeight = "600";
      nameEl.textContent = m.name;

      const subEl = document.createElement("div");
      subEl.className = m.already_in_ryadom ? "status-online" : "muted";
      subEl.style.fontSize = "12px";
      subEl.textContent = m.already_in_ryadom
        ? `Уже зарегистрирован в «Рядом» ✓ (${m.matched_user_name})`
        : "Ещё нет в приложении — отправь приглашение";
      left.appendChild(nameEl);
      left.appendChild(subEl);

      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = m.already_in_circle ? "btn btn-sm btn-ghost" : "btn btn-sm btn-primary";
      addBtn.disabled = Boolean(m.already_in_circle);
      addBtn.textContent = m.already_in_circle ? "В друзьях ✓" : m.already_in_ryadom ? "+ В друзья" : "Пригласить";
      addBtn.addEventListener("click", async () => {
        if (!m.already_in_ryadom) {
          const url = $("myInviteUrlBox").dataset.inviteUrl || window.location.origin;
          openTelegramShare(url, `${m.name}, давай добавимся в «Рядом» — зарегистрируйся по моей ссылке, и ты сразу появишься у меня в друзьях:`);
          return;
        }
        try {
          await api("/api/friends", {
            method: "POST",
            body: JSON.stringify({
              name: m.name.slice(0, 40),
              relation: "Из контактов",
              orbit: 2,
              avatar_emoji: "🤍",
              telegram_username: m.telegram_username || "",
              phone: rawContactsMap.get(m.name) || "",
            }),
          });
          addBtn.disabled = true;
          addBtn.textContent = "В друзьях ✓";
          await refreshWorkspace();
          showToast(`${m.name} добавлен(а) в друзья!`);
        } catch (err) {
          if (err.status === 402) openPaywall();
          else showToast(err.message);
        }
      });

      row.appendChild(left);
      row.appendChild(addBtn);
      box.appendChild(row);
    });
  }

  async function processScannedContacts(contactsList) {
    if (!contactsList.length) {
      showToast("Контакты с номерами не найдены");
      return;
    }
    const rawMap = new Map();
    contactsList.forEach((c) => {
      if (c.name && c.phone) rawMap.set(c.name, c.phone);
    });
    const data = await api("/api/contacts/match", {
      method: "POST",
      body: JSON.stringify({ contacts: contactsList }),
    });
    renderContactMatches(data.matches || [], rawMap);
    showToast(`Проверено контактов: ${data.matches?.length || 0}, уже в «Рядом»: ${data.in_ryadom_count || 0}`);
  }

  async function loadCapsule() {
    const qs = state.capsuleFilter ? `?kind=${encodeURIComponent(state.capsuleFilter)}` : "";
    const data = await api(`/api/capsule${qs}`);
    state.replies = data.replies || [];
    renderCapsule();
  }

  async function loadInbox(markSeen = false) {
    const data = await api("/api/inbox");
    const items = data.inbox || [];
    const latestId = items[0]?.moment_id || 0;
    if (
      state.lastKnownLatestInboxId > 0 &&
      latestId > state.lastKnownLatestInboxId &&
      "Notification" in window &&
      Notification.permission === "granted"
    ) {
      try {
        new Notification(`${items[0].author_name} просит побыть рядом 🤍`, {
          body: items[0].note || items[0].mood_label,
          icon: "/static/icon.svg",
        });
      } catch (_e) {}
    }
    if (latestId > state.lastKnownLatestInboxId) {
      state.lastKnownLatestInboxId = latestId;
    }
    state.inbox = items;
    state.unseenInbox = data.unseen_count || 0;

    if (markSeen && state.unseenInbox > 0) {
      await api("/api/inbox/mark-seen", { method: "POST" }).catch(() => {});
      state.unseenInbox = 0;
    }
    renderInboxBadge();
    renderInbox();
  }

  function startInboxPolling() {
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(() => {
      if (state.user) {
        loadInbox(state.activeTab === "inbox").catch(() => {});
      }
    }, 12000);
  }

  async function tryConsumePendingInvite() {
    if (!state.pendingInviteCode || !state.user) return;
    const code = state.pendingInviteCode;
    state.pendingInviteCode = "";
    window.history.replaceState({}, "", "/");
    try {
      const res = await api(`/api/invites/${encodeURIComponent(code)}/connect`, { method: "POST" });
      showToast(`Вы и ${res.inviter_name} теперь в друзьях 🤍`);
    } catch (err) {
      if (err.status !== 400) showToast(err.message);
    }
  }

  async function refreshWorkspace(preloadedUser = null, preloadedLimit = null) {
    let meUser = preloadedUser;
    let meLimit = preloadedLimit;
    if (!meUser) {
      const meData = await api("/api/me");
      meUser = meData.user;
      meLimit = meData.free_friends_limit ?? 0;
    }
    state.user = meUser;
    state.freeLimit = meLimit ?? 0;

    await tryConsumePendingInvite();
    if (state.pendingInviteCode === "" && window.location.pathname.startsWith("/invite/")) {
      window.history.replaceState({}, "", "/");
    }

    const [friendsData, momentsData, inboxData] = await Promise.all([
      api("/api/friends"),
      api("/api/moments"),
      api("/api/inbox"),
    ]);
    state.friends = friendsData.friends || [];
    state.moments = momentsData.moments || [];
    state.inbox = inboxData.inbox || [];
    state.unseenInbox = inboxData.unseen_count || 0;
    if (state.inbox[0]?.moment_id) {
      state.lastKnownLatestInboxId = state.inbox[0].moment_id;
    }

    $("onboardingView").classList.add("hidden");
    $("bottomNav").classList.remove("hidden");
    renderHeader();
    renderOrbitMap();
    renderActiveMoment();
    renderInboxBadge();
    renderInbox();
    renderFriendsList();
    switchTab(state.activeTab);
    startInboxPolling();
  }

  // --- Telegram Auth & UI ---

  function setupTelegramAuthUI() {
    window.onRyadomTelegramAuth = async (tgUser) => {
      try {
        await api("/api/auth/telegram", { method: "POST", body: JSON.stringify(tgUser) });
        await refreshWorkspace();
        showToast("Вход через Telegram выполнен");
      } catch (err) {
        showToast(err.message);
      }
    };

    const box = $("tgAuthBox");
    const mount = $("tgWidgetMount");
    if (state.authConfig.telegram_enabled && state.authConfig.telegram_bot_username) {
      box.classList.remove("hidden");
      mount.innerHTML = "";
      const script = document.createElement("script");
      script.async = true;
      script.src = "https://telegram.org/js/telegram-widget.js?22";
      script.setAttribute("data-telegram-login", state.authConfig.telegram_bot_username);
      script.setAttribute("data-size", "large");
      script.setAttribute("data-radius", "12");
      script.setAttribute("data-onauth", "onRyadomTelegramAuth(user)");
      script.setAttribute("data-request-access", "write");
      mount.appendChild(script);
    } else {
      box.classList.add("hidden");
    }
  }

  function openPaywall() { $("paywallModal").classList.remove("hidden"); }
  function closePaywall() { $("paywallModal").classList.add("hidden"); }

  function bindEvents() {
    // Auth mode tabs
    $("tabBtnRegister").addEventListener("click", () => {
      $("tabBtnRegister").classList.add("active");
      $("tabBtnLogin").classList.remove("active");
      $("registerForm").classList.remove("hidden");
      $("loginForm").classList.add("hidden");
    });
    $("tabBtnLogin").addEventListener("click", () => {
      $("tabBtnLogin").classList.add("active");
      $("tabBtnRegister").classList.remove("active");
      $("loginForm").classList.remove("hidden");
      $("registerForm").classList.add("hidden");
    });

    document.querySelectorAll(".emoji-pick").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedEmoji = btn.dataset.emoji;
        document.querySelectorAll(".emoji-pick").forEach((b) => b.classList.toggle("active", b === btn));
      });
    });

    $("registerForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/auth/register", {
          method: "POST",
          body: JSON.stringify({
            name: $("regNameInput").value.trim(),
            login: $("regLoginInput").value.trim(),
            password: $("regPasswordInput").value,
            avatar_emoji: state.selectedEmoji,
            invite_code: state.pendingInviteCode,
          }),
        });
        state.pendingInviteCode = "";
        window.history.replaceState({}, "", "/");
        await refreshWorkspace();
        showToast(
          res.connected_with
            ? `Аккаунт создан! Вы и ${res.connected_with} теперь в друзьях 🤍`
            : "Аккаунт создан! Пригласи близких во вкладке «Друзья»"
        );
      } catch (err) {
        showToast(err.message);
      }
    });

    $("loginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({
            login: $("loginIdInput").value.trim(),
            password: $("loginPasswordInput").value,
          }),
        });
        window.history.replaceState({}, "", "/");
        await refreshWorkspace();
        showToast("С возвращением в тёплый круг 🤍");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("logoutTopBtn").addEventListener("click", async () => {
      await api("/api/auth/logout", { method: "POST" }).catch(() => {});
      clearInterval(state.pollTimer);
      state.user = null;
      state.lastSentMoment = null;
      renderHeader();
      $("bottomNav").classList.add("hidden");
      $("tabHome").classList.add("hidden");
      $("tabInbox").classList.add("hidden");
      $("tabCapsule").classList.add("hidden");
      $("tabCircle").classList.add("hidden");
      $("onboardingView").classList.remove("hidden");
      showToast("Вы вышли из аккаунта");
    });

    $("tgDeeplinkBtn")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/auth/telegram-deeplink/start", { method: "POST" });
        window.open(res.bot_url, "_blank", "noopener");
        $("tgHintText").textContent = "Подтверди запуск в открывшемся чате Telegram — вход выполнится сам...";
        let attempts = 0;
        const pollTimer = setInterval(async () => {
          attempts += 1;
          if (attempts > 80) { clearInterval(pollTimer); return; }
          try {
            const st = await api(`/api/auth/telegram-deeplink/poll/${encodeURIComponent(res.code)}`);
            if (st.status === "authenticated") {
              clearInterval(pollTimer);
              await refreshWorkspace();
              showToast("Вход через Telegram выполнен 🤍");
            }
          } catch (_e) { clearInterval(pollTimer); }
        }, 1500);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("startDemoBtn").addEventListener("click", async () => {
      try {
        await api("/api/auth/guest", {
          method: "POST",
          body: JSON.stringify({ name: "Саша", avatar_emoji: "🤍", invite_code: state.pendingInviteCode }),
        });
        await api("/api/me/demo-seed", { method: "POST" });
        await refreshWorkspace();
        showToast("Демо-круг открыт: проверь вкладку «Сигналы»!");
      } catch (err) {
        showToast(err.message);
      }
    });

    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("goCircleQuickBtn").addEventListener("click", () => switchTab("circle"));
    $("goInviteFriendsBtn").addEventListener("click", () => switchTab("circle"));

    document.querySelectorAll(".orbit-ring, .orbit-select").forEach((el) => {
      el.addEventListener("click", () => {
        state.selectedOrbit = Number(el.dataset.orbit);
        state.selectedFriendIds = [];
        renderOrbitMap();
      });
    });

    document.querySelectorAll(".mood-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedMood = btn.dataset.mood;
        document.querySelectorAll(".mood-btn").forEach((b) => b.classList.toggle("active", b === btn));
      });
    });

    $("sendSignalBtn").addEventListener("click", async () => {
      const btn = $("sendSignalBtn");
      btn.disabled = true;
      try {
        const res = await api("/api/moments", {
          method: "POST",
          body: JSON.stringify({
            mood_level: state.selectedMood,
            note: $("momentNoteInput").value.trim(),
            target_orbit: state.selectedOrbit,
            friend_ids: state.selectedFriendIds.length ? state.selectedFriendIds : null,
          }),
        });
        state.lastSentMoment = res.moment;
        $("momentNoteInput").value = "";
        await refreshWorkspace();
        if (res.moment.delivered_count > 0) {
          showToast(`Отправлено внутри приложения: ${res.moment.delivered_to.join(", ")} 🤍`);
        } else {
          showToast("Добавь зарегистрированных друзей во вкладке «Друзья»");
        }
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    });

    // Enable browser / PWA notifications
    $("enablePushBtn").addEventListener("click", async () => {
      if (!("Notification" in window)) {
        showToast("Уведомления поддерживаются после добавления на экран «Домой»");
        return;
      }
      const perm = await Notification.requestPermission();
      showToast(perm === "granted" ? "Уведомления о сигналах друзей включены 🔔" : "Разрешение на уведомления не выдано");
    });

    // In-App Reply Modal controls
    $("closeReplyModalBtn").addEventListener("click", closeReplyModal);
    $("inAppReplyModal").addEventListener("click", (e) => {
      if (e.target === $("inAppReplyModal")) closeReplyModal();
    });
    document.querySelectorAll(".inapp-kind-pick").forEach((b) => {
      b.addEventListener("click", () => switchInAppReplyKind(b.dataset.kind));
    });
    $("inAppVoiceRecBtn").addEventListener("click", startInAppVoice);
    $("inAppVoiceStopBtn").addEventListener("click", () => {
      if (state.mediaRecorder?.state === "recording") state.mediaRecorder.stop();
    });
    $("inAppVoiceFile").addEventListener("change", (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      state.recBlob = f;
      state.recMime = f.type || "audio/mp4";
      $("inAppVoicePreview").src = URL.createObjectURL(f);
      $("inAppVoicePreview").classList.remove("hidden");
    });
    $("inAppVideoRecBtn").addEventListener("click", startInAppVideo);
    $("inAppVideoStopBtn").addEventListener("click", () => {
      if (state.mediaRecorder?.state === "recording") state.mediaRecorder.stop();
    });
    $("inAppVideoFile").addEventListener("change", (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      state.recBlob = f;
      state.recMime = f.type || "video/mp4";
      $("inAppVideoLive").classList.add("hidden");
      $("inAppVideoPreview").src = URL.createObjectURL(f);
      $("inAppVideoPreview").classList.remove("hidden");
    });
    $("inAppPhotoFile").addEventListener("change", (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      state.recBlob = f;
      state.recMime = f.type || "image/jpeg";
      $("inAppPhotoPreview").src = URL.createObjectURL(f);
      $("inAppPhotoPreview").classList.remove("hidden");
    });

    $("sendInAppReplyBtn").addEventListener("click", async () => {
      if (!state.replyTargetMomentId) return;
      const fd = new FormData();
      fd.append("kind", state.replyKind);
      fd.append("duration_sec", String(state.recDuration || 0));
      if (state.replyKind === "text") {
        const txt = $("inAppReplyText").value.trim();
        if (!txt) { showToast("Напиши пару тёплых слов"); return; }
        fd.append("text_content", txt);
      } else {
        if (!state.recBlob) { showToast("Сначала запиши или выбери файл"); return; }
        fd.append("text_content", $("inAppCaptionInput").value.trim());
        const ext = (state.recMime.split("/")[1] || "bin").replace("mpeg", "mp3");
        fd.append("media", state.recBlob, `reply.${ext}`);
      }
      const btn = $("sendInAppReplyBtn");
      btn.disabled = true;
      try {
        await api(`/api/inbox/${state.replyTargetMomentId}/replies`, { method: "POST", body: fd });
        closeReplyModal();
        await loadInbox(true);
        showToast("Тепло отправлено другу прямо в приложение 🤍");
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    });

    // Capsule filters & random
    document.querySelectorAll(".capsule-filter").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.capsuleFilter = btn.dataset.kind || "";
        document.querySelectorAll(".capsule-filter").forEach((b) => b.classList.toggle("active", b === btn));
        loadCapsule().catch((e) => showToast(e.message));
      });
    });

    $("randomWarmthBtn").addEventListener("click", () => {
      const spot = $("spotlightWarmthCard");
      if (!state.replies.length) {
        showToast("Копилка пока пуста");
        return;
      }
      const pick = state.replies[Math.floor(Math.random() * state.replies.length)];
      spot.innerHTML = "";
      const label = document.createElement("div");
      label.className = "muted";
      label.style.marginBottom = "8px";
      label.textContent = "✨ Случайное тёплое напоминание для тебя:";
      spot.appendChild(label);
      spot.appendChild(buildReplyElement(pick));
      spot.classList.remove("hidden");
    });

    // App Registration Invite sharing (1-time invite to register & auto-friend!)
    $("shareAppInviteTgBtn").addEventListener("click", () => {
      const url = $("myInviteUrlBox").dataset.inviteUrl || window.location.origin;
      const name = state.user?.name || "Я";
      openTelegramShare(
        url,
        `${name} приглашает тебя в приложение «Рядом». Зарегистрируйся по ссылке — мы сразу появимся друг у друга в друзьях, чтобы поддерживать друг друга без лишних слов:`
      );
    });

    $("shareAppInviteNativeBtn").addEventListener("click", async () => {
      const url = $("myInviteUrlBox").dataset.inviteUrl || window.location.origin;
      const text = "Зарегистрируйся по моей ссылке в «Рядом» — мы сразу станем друзьями на карте поддержки:";
      if (navigator.share) {
        try { await navigator.share({ title: "Рядом — приглашение в друзья", text, url }); return; } catch (_e) {}
      }
      await navigator.clipboard.writeText(`${text} ${url}`).catch(() => {});
      showToast("Приглашение скопировано");
    });

    $("copyAppInviteBtn").addEventListener("click", async () => {
      const url = $("myInviteUrlBox").dataset.inviteUrl || window.location.origin;
      await navigator.clipboard.writeText(url).catch(() => {});
      showToast("Ссылка-приглашение скопирована");
    });

    $("findRegisteredFriendForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/friends/find-and-add", {
          method: "POST",
          body: JSON.stringify({
            query: $("findFriendQueryInput").value.trim(),
            orbit: Number($("findFriendOrbitSelect").value),
            relation: "Близкий друг",
          }),
        });
        $("findFriendQueryInput").value = "";
        await refreshWorkspace();
        showToast(`${res.friend.name} найден(а) и добавлен(а) в друзья 🤍`);
      } catch (err) {
        if (err.status === 402) openPaywall();
        else showToast(err.message);
      }
    });

    $("scanNativeContactsBtn").addEventListener("click", async () => {
      if (!("contacts" in navigator && "ContactsManager" in window)) {
        showToast("На iPhone нажми «Импорт .vcf»");
        return;
      }
      try {
        const picked = await navigator.contacts.select(["name", "tel"], { multiple: true });
        const list = (picked || [])
          .map((c) => ({ name: (c.name && c.name[0]) || "Друг", phone: (c.tel && c.tel[0]) || "" }))
          .filter((c) => c.phone);
        await processScannedContacts(list);
      } catch (err) {
        if (err.name !== "AbortError") showToast("Не удалось открыть контакты");
      }
    });

    $("vcfFileInput").addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      try {
        const parsed = parseVCard(await file.text());
        await processScannedContacts(parsed);
      } catch (err) {
        showToast(err.message || "Не удалось прочитать файл .vcf");
      } finally {
        e.target.value = "";
      }
    });

    $("planBadgeBtn").addEventListener("click", () => {
      if (state.freeLimit > 0 || state.user?.plan === "plus") openPaywall();
      else switchTab("circle");
    });
    $("openPaywallBtn").addEventListener("click", openPaywall);
    $("closePaywallBtn").addEventListener("click", closePaywall);
    $("paywallModal").addEventListener("click", (e) => { if (e.target === $("paywallModal")) closePaywall(); });

    $("activatePlusDemoBtn").addEventListener("click", async () => {
      try {
        await api("/api/me/upgrade-demo", { method: "POST" });
        closePaywall();
        await refreshWorkspace();
        showToast("Тариф «Тёплый дом · Plus» включён");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("toggleThemeBtn").addEventListener("click", () => {
      const current = localStorage.getItem("ryadom_theme") || "obsidian";
      applyTheme(current === "ivory" ? "obsidian" : "ivory");
    });

    $("seedDemoInsideBtn").addEventListener("click", async () => {
      try {
        await api("/api/me/demo-seed", { method: "POST" });
        await refreshWorkspace();
        await loadCapsule();
        showToast("Демо-друзья и входящий сигнал загружены");
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  function readBootstrap() {
    const el = $("ryadomBootstrap");
    if (!el) return null;
    try {
      return JSON.parse(el.textContent || "{}");
    } catch (_e) {
      return null;
    }
  }

  function showOnboardingScreen() {
    setupTelegramAuthUI();
    $("onboardingView").classList.remove("hidden");
    $("bottomNav").classList.add("hidden");
  }

  async function checkInviteUrlBanner(boot) {
    if (boot?.inviter) {
      state.pendingInviteCode = boot.pending_invite_code || boot.inviter.invite_code || "";
      $("inviterBannerTitle").textContent = `${boot.inviter.avatar_emoji || "🤍"} ${boot.inviter.name} приглашает вас в друзья!`;
      $("inviterBanner").classList.remove("hidden");
      return;
    }
    if (!window.location.pathname.startsWith("/invite/")) return;
    const parts = window.location.pathname.split("/").filter(Boolean);
    const code = parts[1] || "";
    if (!code) return;
    state.pendingInviteCode = code;
    try {
      const data = await api(`/api/public/user-invite/${encodeURIComponent(code)}`);
      $("inviterBannerTitle").textContent = `${data.inviter.avatar_emoji || "🤍"} ${data.inviter.name} приглашает вас в друзья!`;
      $("inviterBanner").classList.remove("hidden");
    } catch (_e) {}
  }

  async function init() {
    applyTheme(localStorage.getItem("ryadom_theme") || "obsidian");
    bindEvents();

    const boot = readBootstrap();
    if (boot?.auth_config) {
      state.authConfig = boot.auth_config;
    }

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }

    // Load invite banner (instant via SSR bootstrap, or non-blocking fallback)
    const invitePromise = checkInviteUrlBanner(boot);

    // Only load telegram.org SDK if actually opened inside Telegram Mini App
    await loadTelegramWebAppSdkIfNeeded();

    const tgWebAppInitData = window.Telegram?.WebApp?.initData;
    if (tgWebAppInitData) {
      window.Telegram.WebApp.ready?.();
      window.Telegram.WebApp.expand?.();
      try {
        await api("/api/auth/telegram-webapp", {
          method: "POST",
          body: JSON.stringify({ init_data: tgWebAppInitData }),
        });
      } catch (_err) {}
    }

    if (!boot) {
      try {
        state.authConfig = await api("/api/auth/config");
      } catch (_err) {
        state.authConfig = { telegram_enabled: false, telegram_bot_username: null };
      }
    }

    await invitePromise;

    // Fast path for unauthenticated visitors (zero extra API calls, instant render!)
    if (boot && !boot.authenticated && !tgWebAppInitData) {
      showOnboardingScreen();
      return;
    }

    try {
      await refreshWorkspace(
        tgWebAppInitData ? null : boot?.user || null,
        boot?.free_friends_limit ?? null
      );
    } catch (_err) {
      showOnboardingScreen();
    }
  }

  init();
})();
