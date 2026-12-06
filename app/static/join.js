(() => {
  "use strict";

  const parts = window.location.pathname.split("/").filter(Boolean);
  const inviteToken = parts[parts.length - 1] || "";
  const $ = (id) => document.getElementById(id);

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  async function loadInvite() {
    try {
      const res = await fetch(`/api/public/invites/${encodeURIComponent(inviteToken)}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Not found");
      const inv = data.invite;
      $("joinLoading").classList.add("hidden");
      $("joinCard").classList.remove("hidden");

      $("inviterEmoji").textContent = inv.inviter_emoji || "🤍";
      $("inviterHeadline").textContent = `${inv.inviter_name} зовёт тебя в свой круг`;
      $("orbitBadge").textContent = `Орбита ${inv.orbit} · ${inv.relation}`;
      $("acceptNameInput").value = inv.friend_name || "";
      if (inv.telegram_username) {
        $("acceptTgInput").value = `@${inv.telegram_username}`;
      }
      if (inv.status === "accepted") {
        $("acceptBtn").querySelector("span:last-child").textContent = "Обновить данные — я уже в кругу";
      }
    } catch (_err) {
      $("joinLoading").classList.add("hidden");
      $("joinError").classList.remove("hidden");
    }
  }

  $("acceptForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("acceptBtn");
    btn.disabled = true;
    try {
      const res = await fetch(`/api/public/invites/${encodeURIComponent(inviteToken)}/accept`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("acceptNameInput").value.trim(),
          telegram_username: $("acceptTgInput").value.trim(),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Ошибка принятия");
      $("joinCard").classList.add("hidden");
      $("joinDoneCard").classList.remove("hidden");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  loadInvite();
})();
