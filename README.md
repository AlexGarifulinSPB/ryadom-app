# Ryadom — Close-Circle Emotional Support PWA

[![Website](https://img.shields.io/badge/Website-gruppa--alfa.tech%2Fryadom-D4AA5A?style=flat-square)](https://gruppa-alfa.tech/ryadom/)
[![Stack](https://img.shields.io/badge/Stack-FastAPI%20%7C%20SSR%20%2B%20PWA%20%7C%20SQLite-28B47E?style=flat-square)](https://gruppa-alfa.tech/ryadom/)
[![License](https://img.shields.io/badge/License-MIT-blue?style=flat-square)](LICENSE)

**Ryadom (NearBy Circle)** is a calm, private Freemium Social SaaS PWA built around close friend orbits, a one-tap *"I need support right now"* signal, in-app voice/video-circle/photo replies, and a personal Warmth Jar.

## Highlights

- **Mutual Invite-Only Orbits:** Personal invite links (`/invite/{code}`) automatically establish mutual friend orbits — no public feeds or algorithms.
- **Ultra-Light Mobile Delivery:** Server-rendered invite screens + split JS bundles (`< 12 KB` gzipped) with `AbortController` fetch timeouts for flaky mobile networks.
- **Tested & Self-Contained:** Zero external runtime bloat; includes full `pytest` suite.

## Quick Start

```bash
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
pytest -v
```

Product page: https://gruppa-alfa.tech/ryadom/
