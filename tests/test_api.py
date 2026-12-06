import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.main import app, reply_rate_limiter


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RYADOM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RYADOM_DISABLE_WEBHOOK_SYNC", "1")
    reply_rate_limiter.reset()
    with TestClient(app) as tc:
        yield tc


def test_health_and_pages(client: TestClient):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"

    home = client.get("/")
    assert home.status_code == 200
    assert "Рядом" in home.text

    reg_page = client.get("/register")
    assert reg_page.status_code == 200
    assert "Создать аккаунт" in reg_page.text
    assert 'id="onboardingView" class="card"' in reg_page.text
    assert "https://telegram.org/js/telegram-web-app.js" not in reg_page.text

    assert client.head("/").status_code == 200
    assert client.head("/register").status_code == 200

    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200

    cfg = client.get("/api/auth/config")
    assert cfg.status_code == 200
    assert cfg.json()["telegram_enabled"] is False


def test_unlimited_friends_by_default_during_testing(client: TestClient):
    auth = client.post("/api/auth/guest", json={"name": "Саша", "avatar_emoji": "🤍"})
    assert auth.status_code in (200, 201)
    assert auth.json()["free_friends_limit"] == 0

    for i in range(1, 7):
        r = client.post(
            "/api/friends",
            json={"name": f"Друг {i}", "relation": "Близкий", "orbit": (i % 3) + 1, "avatar_emoji": "✨"},
        )
        assert r.status_code == 201, f"Friend {i} blocked unexpectedly: {r.text}"
    assert len(client.get("/api/friends").json()["friends"]) == 6


def test_guest_auth_freemium_limit_and_upgrade(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RYADOM_FREE_FRIENDS_LIMIT", "3")
    auth = client.post("/api/auth/guest", json={"name": "Саша", "avatar_emoji": "🤍"})
    assert auth.status_code in (200, 201)
    assert auth.json()["user"]["plan"] == "free"

    for idx, (fname, orbit) in enumerate([("Даша", 1), ("Макс", 2), ("Алина", 2)], start=1):
        r = client.post(
            "/api/friends",
            json={"name": fname, "relation": "Близкий", "orbit": orbit, "avatar_emoji": "✨"},
        )
        assert r.status_code == 201, f"Friend {idx} failed: {r.text}"

    blocked = client.post(
        "/api/friends",
        json={"name": "demo_staff", "relation": "Друг", "orbit": 3, "avatar_emoji": "☕"},
    )
    assert blocked.status_code == 402
    assert blocked.json()["detail"]["code"] == "FREE_LIMIT_REACHED"

    up = client.post("/api/me/upgrade-demo")
    assert up.status_code == 200
    assert up.json()["user"]["plan"] == "plus"

    fourth = client.post(
        "/api/friends",
        json={"name": "demo_staff", "relation": "Друг", "orbit": 3, "avatar_emoji": "☕"},
    )
    assert fourth.status_code == 201


def test_moment_guest_replies_media_security_and_capsule(client: TestClient):
    client.post("/api/auth/guest", json={"name": "Саша", "avatar_emoji": "🤍"})

    m_res = client.post(
        "/api/moments",
        json={"mood_level": "voices", "note": "Устал, хочу услышать своих", "target_orbit": 2},
    )
    assert m_res.status_code == 201
    share_token = m_res.json()["moment"]["share_token"]

    pub = client.get(f"/api/public/moments/{share_token}")
    assert pub.status_code == 200
    assert pub.json()["moment"]["author_name"] == "Саша"

    guest_html = client.get(f"/r/{share_token}")
    assert guest_html.status_code == 200

    t_rep = client.post(
        f"/api/public/moments/{share_token}/replies",
        data={"friend_name": "Даша", "friend_emoji": "🤍", "kind": "text", "text_content": "Я рядом!"},
    )
    assert t_rep.status_code == 201
    assert t_rep.json()["reply"]["friend_name"] == "Даша"

    v_rep = client.post(
        f"/api/public/moments/{share_token}/replies",
        data={"friend_name": "Макс", "friend_emoji": "☕", "kind": "voice", "duration_sec": "12"},
        files={"media": ("voice.mp4", b"\x00\x00\x00\x20ftypisom", "audio/mp4")},
    )
    assert v_rep.status_code == 201
    media_url = v_rep.json()["reply"]["media_url"]
    assert media_url.startswith("/api/media/")

    media_get = client.get(media_url)
    assert media_get.status_code == 200
    assert media_get.content == b"\x00\x00\x00\x20ftypisom"

    bad_mime = client.post(
        f"/api/public/moments/{share_token}/replies",
        data={"friend_name": "Хакер", "kind": "voice"},
        files={"media": ("evil.html", b"<script>alert(1)</script>", "text/html")},
    )
    assert bad_mime.status_code == 422

    traversal = client.get("/api/media/..%2F..%2Fetc%2Fpasswd")
    assert traversal.status_code in (400, 404)

    cap = client.get("/api/capsule")
    assert cap.status_code == 200
    assert len(cap.json()["replies"]) == 2

    filtered = client.get("/api/capsule?kind=voice")
    assert filtered.status_code == 200
    assert len(filtered.json()["replies"]) == 1
    assert filtered.json()["replies"][0]["friend_name"] == "Макс"


def test_demo_seed_idempotent(client: TestClient):
    client.post("/api/auth/guest", json={"name": "Саша", "avatar_emoji": "🤍"})
    s1 = client.post("/api/me/demo-seed")
    assert s1.status_code == 200
    s2 = client.post("/api/me/demo-seed")
    assert s2.status_code == 200

    friends = client.get("/api/friends").json()["friends"]
    capsule = client.get("/api/capsule").json()["replies"]
    assert len(friends) == 3
    assert len(capsule) == 3


def test_telegram_login_widget_and_webapp_hmac(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    bot_token = "123456:TEST_BOT_TOKEN_FOR_HMAC"
    monkeypatch.setenv("RYADOM_TG_BOT_TOKEN", bot_token)
    monkeypatch.setenv("RYADOM_TG_BOT_USERNAME", "ryadom_test_bot")

    cfg = client.get("/api/auth/config")
    assert cfg.status_code == 200
    assert cfg.json() == {"telegram_enabled": True, "telegram_bot_username": "ryadom_test_bot"}

    now = int(time.time())
    payload = {
        "id": 987654321,
        "first_name": "Александр",
        "username": "alex_test",
        "auth_date": now,
    }
    check_str = "\n".join(f"{k}={payload[k]}" for k in sorted(payload.keys()))
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    payload["hash"] = hmac.new(secret_key, check_str.encode("utf-8"), hashlib.sha256).hexdigest()

    ok_login = client.post("/api/auth/telegram", json=payload)
    assert ok_login.status_code == 200
    assert ok_login.json()["user"]["telegram_id"] == 987654321
    assert ok_login.json()["user"]["telegram_username"] == "alex_test"

    bad_payload = dict(payload, hash="0" * 64)
    bad_login = client.post("/api/auth/telegram", json=bad_payload)
    assert bad_login.status_code == 401

    # Mini App initData HMAC check
    tg_user_json = json.dumps({"id": 11223344, "first_name": "Даша", "username": "dasha_tg"}, separators=(",", ":"))
    fields = {"auth_date": str(now), "query_id": "AAHdF6IQAAAAAN0XohDhrOrc", "user": tg_user_json}
    wa_check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields.keys()))
    wa_secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    fields["hash"] = hmac.new(wa_secret, wa_check.encode("utf-8"), hashlib.sha256).hexdigest()
    init_data = urlencode(fields)

    wa_ok = client.post("/api/auth/telegram-webapp", json={"init_data": init_data})
    assert wa_ok.status_code == 200
    assert wa_ok.json()["user"]["telegram_id"] == 11223344

    wa_bad = client.post("/api/auth/telegram-webapp", json={"init_data": init_data + "tamper"})
    assert wa_bad.status_code == 401


def test_friend_telegram_invite_and_accept_flow(client: TestClient):
    client.post("/api/auth/guest", json={"name": "Саша", "telegram_username": "@sasha_dev"})
    f_res = client.post(
        "/api/friends",
        json={"name": "Макс", "relation": "Друг", "orbit": 2, "telegram_username": "@maks_dev"},
    )
    assert f_res.status_code == 201
    friend = f_res.json()["friend"]
    assert friend["status"] == "invited"
    assert friend["telegram_username"] == "maks_dev"
    inv_token = friend["invite_token"]

    join_html = client.get(f"/join/{inv_token}")
    assert join_html.status_code == 200

    pub_inv = client.get(f"/api/public/invites/{inv_token}")
    assert pub_inv.status_code == 200
    assert pub_inv.json()["invite"]["inviter_name"] == "Саша"

    acc = client.post(
        f"/api/public/invites/{inv_token}/accept",
        json={"name": "Макс", "telegram_username": "@maks_real"},
    )
    assert acc.status_code == 200
    assert acc.json()["friend"]["status"] == "accepted"
    assert acc.json()["friend"]["telegram_username"] == "maks_real"

    friends_after = client.get("/api/friends").json()["friends"]
    assert friends_after[0]["status"] == "accepted"


def test_contacts_scan_and_phone_hash_matching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RYADOM_DATA_DIR", str(tmp_path))
    reply_rate_limiter.reset()

    with TestClient(app) as user1, TestClient(app) as user2:
        user1.post("/api/auth/guest", json={"name": "Даша", "telegram_username": "dasha_love"})
        bind = user1.post("/api/me/phone", json={"phone": "+7 (999) 123-45-67"})
        assert bind.status_code == 200
        assert bind.json()["has_phone"] is True

        me1 = user1.get("/api/me").json()["user"]
        assert me1["has_phone"] is True
        assert "phone_hash" not in me1

        user2.post("/api/auth/guest", json={"name": "Саша"})
        scan = user2.post(
            "/api/contacts/match",
            json={
                "contacts": [
                    {"name": "family_contact_b", "phone": "89991234567"},
                    {"name": "Неизвестный", "phone": "+7 911 000 00 00"},
                ]
            },
        )
        assert scan.status_code == 200
        data = scan.json()
        assert data["in_ryadom_count"] == 1
        first = data["matches"][0]
        assert first["name"] == "family_contact_b"
        assert first["already_in_ryadom"] is True
        assert first["matched_user_name"] == "Даша"
        assert first["telegram_username"] == "dasha_love"


def test_telegram_deeplink_login_via_webhook(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    bot_token = "999888:DEEPLINK_BOT_TOKEN"
    monkeypatch.setenv("RYADOM_TG_BOT_TOKEN", bot_token)
    monkeypatch.setenv("RYADOM_TG_BOT_USERNAME", "ryadom_circle_bot")

    start = client.post("/api/auth/telegram-deeplink/start")
    assert start.status_code == 200
    code = start.json()["code"]
    assert start.json()["bot_url"] == f"https://t.me/ryadom_circle_bot?start=login_{code}"

    p1 = client.get(f"/api/auth/telegram-deeplink/poll/{code}")
    assert p1.status_code == 200
    assert p1.json()["status"] == "pending"

    bad_wh = client.post("/api/telegram/webhook/wrongsecret", json={"message": {"text": f"/start login_{code}"}})
    assert bad_wh.status_code == 403

    good_secret = hmac.new(bot_token.encode("utf-8"), b"ryadom-tg-webhook-v1", hashlib.sha256).hexdigest()[:32]
    ok_wh = client.post(
        f"/api/telegram/webhook/{good_secret}",
        json={
            "update_id": 1,
            "message": {
                "chat": {"id": 777001},
                "from": {"id": 777001, "first_name": "Александр", "username": "alex_ryadom"},
                "text": f"/start login_{code}",
            },
        },
    )
    assert ok_wh.status_code == 200

    p2 = client.get(f"/api/auth/telegram-deeplink/poll/{code}")
    assert p2.status_code == 200
    assert p2.json()["status"] == "authenticated"
    assert p2.json()["user"]["telegram_username"] == "alex_ryadom"

    # Re-polling consumed code returns 404
    p3 = client.get(f"/api/auth/telegram-deeplink/poll/{code}")
    assert p3.status_code == 404

    me = client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["user"]["telegram_id"] == 777001


def test_register_login_invite_and_in_app_signal_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RYADOM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RYADOM_DISABLE_WEBHOOK_SYNC", "1")
    reply_rate_limiter.reset()

    with TestClient(app) as sasha, TestClient(app) as dasha, TestClient(app) as maks:
        # 1. Sasha registers with phone + password, logs out, and logs back in
        reg_s = sasha.post(
            "/api/auth/register",
            json={"name": "Саша", "login": "+7 (999) 111-22-33", "password": "secret123", "avatar_emoji": "🤍"},
        )
        assert reg_s.status_code == 201, reg_s.text
        invite_code = reg_s.json()["user"]["invite_code"]
        assert invite_code

        pub_inv = dasha.get(f"/api/public/user-invite/{invite_code}")
        assert pub_inv.status_code == 200
        assert pub_inv.json()["inviter"]["name"] == "Саша"

        # Verify SSR instant-open on /invite/{code} (onboarding & banner unhidden right in HTML, HEAD=200)
        assert dasha.head(f"/invite/{invite_code}").status_code == 200
        inv_html = dasha.get(f"/invite/{invite_code}")
        assert inv_html.status_code == 200
        assert 'id="onboardingView" class="card"' in inv_html.text
        assert 'id="inviterBanner" class="card-soft"' in inv_html.text
        assert "Саша приглашает вас в друзья!" in inv_html.text
        assert "https://telegram.org/js/telegram-web-app.js" not in inv_html.text

        assert sasha.post("/api/auth/logout").status_code == 200
        assert sasha.get("/api/me").status_code == 401

        bad_login = sasha.post("/api/auth/login", json={"login": "89991112233", "password": "wrong"})
        assert bad_login.status_code == 401

        ok_login = sasha.post("/api/auth/login", json={"login": "89991112233", "password": "secret123"})
        assert ok_login.status_code == 200
        assert ok_login.json()["user"]["name"] == "Саша"

        # 2. Dasha registers using Sasha's invite link -> mutual friends automatically!
        reg_d = dasha.post(
            "/api/auth/register",
            json={
                "name": "Даша",
                "login": "@demo_friend",
                "password": "dashapass",
                "avatar_emoji": "✨",
                "invite_code": invite_code,
            },
        )
        assert reg_d.status_code == 201
        assert reg_d.json()["connected_with"] == "Саша"

        sasha_friends = sasha.get("/api/friends").json()["friends"]
        dasha_friends = dasha.get("/api/friends").json()["friends"]
        assert len(sasha_friends) == 1 and sasha_friends[0]["name"] == "Даша" and sasha_friends[0]["is_app_user"] is True
        assert len(dasha_friends) == 1 and dasha_friends[0]["name"] == "Саша" and dasha_friends[0]["is_app_user"] is True

        # 3. Maks registers independently, Sasha finds & adds Maks inside the app by @handle
        assert maks.post(
            "/api/auth/register",
            json={"name": "Макс", "login": "@maks_friend", "password": "makspass", "avatar_emoji": "☕"},
        ).status_code == 201

        find_m = sasha.post(
            "/api/friends/find-and-add",
            json={"query": "@maks_friend", "orbit": 3, "relation": "Друг"},
        )
        assert find_m.status_code == 201
        assert find_m.json()["friend"]["is_app_user"] is True

        # 4. Sasha presses "Мне сейчас непросто" for Orbit 2 (reaches Dasha on Orbit 2, NOT Maks on Orbit 3!)
        mom = sasha.post(
            "/api/moments",
            json={"mood_level": "voices", "note": "Накрыло к вечеру", "target_orbit": 2},
        )
        assert mom.status_code == 201
        m_data = mom.json()["moment"]
        assert m_data["delivered_count"] == 1
        assert m_data["delivered_to"] == ["Даша"]
        moment_id = m_data["id"]

        # Maks inbox is empty (he is on Orbit 3)
        assert maks.get("/api/inbox").json()["inbox"] == []

        # Dasha sees Sasha's signal in her in-app Inbox!
        d_inbox = dasha.get("/api/inbox").json()
        assert d_inbox["unseen_count"] == 1
        assert d_inbox["inbox"][0]["author_name"] == "Саша"
        assert d_inbox["inbox"][0]["moment_id"] == moment_id

        # 5. Dasha replies with voice + words RIGHT INSIDE THE APP (no guest URL needed!)
        rep = dasha.post(
            f"/api/inbox/{moment_id}/replies",
            data={"kind": "voice", "text_content": "Я с тобой, родной!", "duration_sec": "9"},
            files={"media": ("warm.mp4", b"\x00\x00\x00\x20ftypisom", "audio/mp4")},
        )
        assert rep.status_code == 201

        # Sasha sees Dasha's reply inside his "Тут тепло" capsule!
        cap = sasha.get("/api/capsule").json()["replies"]
        assert len(cap) == 1
        assert cap[0]["friend_name"] == "Даша"
        assert cap[0]["text_content"] == "Я с тобой, родной!"
        assert cap[0]["kind"] == "voice"
