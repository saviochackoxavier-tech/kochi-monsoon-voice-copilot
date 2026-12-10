---
title: Kochi Tide & Monsoon Commute Forecaster
emoji: 🌊
colorFrom: gray
colorTo: red
sdk: docker
app_port: 7860
pinned: false
---

# Kochi Tide & Monsoon Commute Forecaster

A tide and monsoon surge forecaster for Kochi commuters: live tide and rainfall,
a flood-safe route, a 45-minute digital twin, and a civic brief.

This file carries the Space metadata. The app is the repository root; the
`Dockerfile` there listens on `$PORT`.

```bash
# 1. Create a Docker Space at https://huggingface.co/new-space
# 2. Copy the Space's git URL, then from the repository root:
git remote add space https://huggingface.co/spaces/<user>/<space>
git push space HEAD:main
```

Set these Space variables (Settings > Variables and secrets):

| Name | Value |
| --- | --- |
| `KOCHI_ENV` | `production` |
| `KOCHI_DEMO` | `1` |
| `KOCHI_SIMULATION` | `0` |
| `KOCHI_SCHEDULER` | `0` |
| `KOCHI_DB` | `/tmp/kochi.db` |

Do not set `GEMINI_API_KEY` unless you have a key: the app runs on the seeded
baseline and says so.

> As of December 2026 a Docker Space needs a paid Hugging Face plan (PRO). This
> folder is ready for that, but nothing was deployed.
