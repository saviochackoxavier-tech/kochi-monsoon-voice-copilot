# Kochi Monsoon Voice Co-Pilot - Vembanad HydroLabs

[![Build with Google Gemini](https://img.shields.io/badge/Build%20with-Google%20Gemini-FF4500?style=flat-square)](https://ai.google.dev/)
[![Tests](https://img.shields.io/badge/tests-286%20backend%20%2B%2032%20end--to--end-101010?style=flat-square)](#7-tests)
[![License: MIT](https://img.shields.io/badge/license-MIT-101010?style=flat-square)](LICENSE)

**Repo:** <https://github.com/saviochackoxavier-tech/kochi-monsoon-voice-copilot>

A bilingual (English, Malayalam, Manglish) voice-first coastal flood router for
Kochi. You talk to it in the rain. It answers with a safe road, a Water Metro
leg, or the truth: do not go.

---

## 1. What it is

Kochi floods from two directions at once. Monsoon rain falls on the city, and a
high tide in the Vembanad backwaters pushes water back up the canals. When the
Mullassery and TP Canal sluice gates lock, storm water has nowhere to go and the
roads become a shallow sea within one hour.

This project is a Progressive Web App built on that fact. It is a voice-first
co-pilot for a rider or driver in the rain, laid out like a Swiss Maritime
navigation chart: `#F4F1EA` paper, black monospace, one hazard orange
`#FF4500`. Panels 1 to 12, a digital twin of the water, a live diagnostics HUD
and a scripted 90-second judge walkthrough.

It answers one question: **can I get there, in this vehicle, right now?**

## 2. Who uses it

| User | What they need |
| --- | --- |
| Two-wheeler and EV scooter riders | A wading limit in millimetres, not a colour on a map. 150 mm of water can short a battery pack. |
| Auto rickshaw and KSRTC bus drivers | Which corridors are still open, and when the next lock cycle starts. |
| Delivery fleets (Zomato, Swiggy, courier) | A safe stop order per rider, with a printable log for the shift. |
| Water Metro commuters | A boat leg stitched to a dry feeder road, so the trip does not end at the jetty. |
| Kochi Municipal Corporation and Ernakulam DDMA | One civic brief per event: route, tide, rainfall, ward, PDF and WhatsApp text. |

## 3. Why normal maps fail in a Kochi monsoon

- **The tide is the other half of the flood.** A map that draws rain only will
  call MG Road passable while the sluice gates are shut and the canal is
  backing up. This app models the gate state and the canal backpressure.
- **Depth is vehicle-specific.** 150 mm drowns an EV scooter. The same water is
  a splash for a 550 mm SUV. One "flooded" pin cannot serve both.
- **You cannot tap a screen in heavy rain.** Wet hands, a helmet, a phone in a
  zip pocket. Voice is the only input that works, and it must survive being
  interrupted mid-sentence.
- **The last 300 metres are the dangerous part.** Sonar on the phone speaker and
  microphone finds an open manhole or a pothole that no satellite image shows.
- **The network dies exactly when you need it.** Kochi monsoon cells drop to
  EDGE or nothing. The app keeps a squall mode and an offline mesh relay.

## 4. Key features

| Feature | What it does |
| --- | --- |
| **Gemini Live bilingual voice** | English, Malayalam and Manglish in one turn. Barge-in: speak over the model and it stops. Tool calling: the model calls the routing, tide and gauge tools instead of inventing numbers. |
| **Hydro-clearance routing** | Each vehicle has a wading limit (EV scooter 150 mm, SUV / bus 550 mm, and so on). The router weights every edge by modelled depth against that limit. |
| **Tidal backpressure model** | Mullassery Canal and TP Canal sluice state, lock countdown and overflow estimate, all shown on the chart bar. |
| **Roads + Water Metro + KSRTC** | One journey can mix a road, a boat leg and a bus leg, with fallback timetables when a road closes. |
| **Gemini Flash CCTV gauge OCR** | A staff gauge frame goes to `gemini-2.5-flash`; the reply is strict JSON (`cm`, `confidence`). A quota-safe fallback keeps the pipeline alive when the key is absent or out of quota. |
| **17-19 kHz acoustic sonar** | The phone chirps, the microphone listens, and the echo is correlated on the device to estimate range to a manhole or pothole. |
| **45-minute digital twin** | A scrubber that projects the crest forward through the graph, with depth, vectors and a gate lock time. |
| **Offline mesh relay** | Hazard packets hop between nearby phones over WebRTC and flush when one of them finds a network. |
| **PDF and WhatsApp briefs** | ReportLab builds the civic hazard brief; the same snapshot becomes a one-message WhatsApp text. |
| **Diagnostics HUD** | `[DIAGNOSTICS]` shows FPS, voice latency budget and instrument state without leaving the chart. |

## 5. Architecture

```mermaid
flowchart LR
    subgraph Client["PWA - frontend/"]
        UI[Chart table<br/>panels 1-12]
        Voice[voice.js<br/>Live WebSocket]
        Acoustic[acoustic.js<br/>FFT on device]
        Sonar[sonar.js<br/>17-19 kHz chirp]
        Twin[DigitalTwinTimeline.js<br/>canvas twin]
        Offline[offline.js + engine.js<br/>squall mode]
    end

    subgraph Server["FastAPI - app/"]
        API[main.py<br/>REST + WebSocket]
        Routing[routing.py<br/>hydro-clearance]
        Tide[tide.py<br/>tide + rain + gates]
        Vision[vision.py<br/>Gemini Flash OCR]
        TwinS[twin.py<br/>45 min projection]
        Brief[hazard_brief/<br/>ReportLab PDF]
        Store[store.py<br/>SQLite]
    end

    Gemini[[Gemini Live API]]
    Flash[[Gemini Flash]]
    NOAA[(NOAA tide)]
    OpenMeteo[(Open-Meteo rain)]

    UI --> API
    Voice <--> Gemini
    Voice --> API
    Acoustic --> API
    Sonar --> API
    Twin --> API
    Offline --> API
    API --> Routing --> Tide
    API --> Vision --> Flash
    API --> TwinS
    API --> Brief
    API --> Store
    Tide --> NOAA
    Tide --> OpenMeteo
```

```
.
├── app/                    FastAPI service
│   ├── main.py             routes, WebSocket bridge, static mount, gzip
│   ├── routing.py          hydro-clearance graph search
│   ├── tide.py             tide, rainfall, sluice gate model
│   ├── twin.py             45-minute crest projection
│   ├── vision.py           Gemini Flash staff-gauge OCR + fallback
│   ├── sonar.py            echo correlation and range estimate
│   ├── voice.py            Gemini Live session and tool calls
│   ├── hazard.py           crowdsourced flood reports
│   ├── mesh.py             bucket-brigade relay
│   └── store.py            SQLite persistence
├── frontend/               PWA, no build step
│   ├── index.html          chart table, panels 1-12
│   ├── styles.css          Swiss Maritime design tokens
│   ├── app.js              map, routing, chart render
│   ├── demo.js             [JUDGE DEMO] runner
│   ├── diagnostics.js      [DIAGNOSTICS] HUD
│   └── components/         digital twin canvas
├── hazard_brief/           ReportLab civic brief
├── benchmark/gauges/       9 labelled synthetic staff-gauge frames
├── demo/                   judge video and screenshots
├── scripts/                benchmark, smoke and recording tools
└── tests/                  286 pytest + 32 Playwright journeys
```

## 6. Case studies

### (a) Evening cloudburst and a Vembanad high-tide lock on MG Road

**Problem.** At 18:40 the rain reaches 96 mm over 24 hours and the tide at
Cochin Port sits at 1.26 m. The Mullassery sluice locks. MG Road takes 637 mm
at the crest node; South Railway Station follows. A rider on an EV scooter wants
Edappally to Thevara. Every map says "25 min via MG Road".

**Architecture.** `tide.py` reads the gate state and the canal backflow, and
`routing.py` weights each edge by modelled depth against the scooter's 150 mm
wading limit. MG Road and South Railway Station become impassable for that
vehicle. The search returns a Marine Drive corridor with a detour note, and
`twin.py` projects the crest forward so the rider can see the next 45 minutes.
The chart bar shows `GATE LOCKS 20 MIN`.

**Outcome.** The chart prints `HYDRO-CLEARANCE DETOUR ACTIVE · 29 MIN ADVISED`.
The direct road is 25 minutes and not rideable. The detour is 29 minutes and
dry. The civic brief records why the call was made.

### (b) Dead zone and a submerged manhole in Panampilly Nagar

**Problem.** A burst floods Panampilly Nagar and the cell network drops. A
submerged manhole sits in the middle of the only dry lane. A fleet van and a
CATS ambulance are both heading in.

**Architecture.** The phone chirps 18 kHz and `sonar.py` correlates the echo to
a range and a confidence. The reading is queued by `mesh.py` as a signed packet.
A nearby phone with signal flushes the queue, so the hazard reaches the server
without the first phone having any network. `hazard_brief/` turns the event into
a ReportLab PDF with the route, the ward and the gate state for DDMA.

**Outcome.** The manhole is on the chart as a hazard node, the ambulance is
rerouted around it, the fleet gets a stop order for that lane, and DDMA receives
one PDF instead of twenty phone calls.

## 7. Usage examples

### (a) Ask in Manglish, get a dry route

1. Open the chart and tap **START MIC** in panel 07 (Voice Co-Pilot).
2. Say: "Edappally vazhi Thevarakku pokan pattumo, scooter aanu?"
3. Gemini Live calls the routing tool with the origin, destination and vehicle.
   It answers in the same language, with the detour and the reason.
4. The chart plots the route, the advisory panel shows
   `HYDRO-CLEARANCE DETOUR ACTIVE`, and the Water Metro fallback appears in
   panel 05 if a road leg closes.

### (b) Read a staff gauge from a camera frame

1. Put a staff-gauge image in `benchmark/gauges/` (or point
   `KOCHI_CAMERA_FEEDS` at a real stream).
2. Call `POST /api/v1/cameras/benchmark` or use **SCAN FEEDS** in panel 10.
3. `vision.py` sends the frame to `gemini-2.5-flash`, gets strict JSON
   (`{"cm": 24, "confidence": 0.87}`) and rejects a low-confidence read.
4. The gauge value updates the graph weight for that node, and the chart redraws
   with the new depth.

### (c) Project the next 45 minutes and hand out a brief

1. In panel 12, press **PLAY 45 MIN** or drag the scrubber.
2. `twin.py` projects the crest through the graph; the canvas draws depth,
   vectors and the gate lock time for each minute.
3. Press **DOWNLOAD PDF LOG** in panel 04 for the ReportLab civic brief, or
   **PREPARE WHATSAPP TEXT** for the one-message version.
4. The same snapshot feeds both, so the PDF and the WhatsApp text cannot
   disagree.

## 8. Quickstart

```bash
git clone https://github.com/saviochackoxavier-tech/kochi-monsoon-voice-copilot.git
cd kochi-monsoon-voice-copilot

python -m venv .venv
.venv/Scripts/activate            # Windows; source .venv/bin/activate on macOS/Linux
pip install -r requirements.txt

cp .env.example .env              # then paste your own key into GEMINI_API_KEY
# Free key: https://aistudio.google.com/apikey

uvicorn app.main:app --reload --port 8099
```

Open <http://127.0.0.1:8099>. With `KOCHI_DEMO=1` in `.env`, the
**[JUDGE DEMO]** button runs the 90-second scripted walkthrough with subtitles.

Run the tests:

```bash
python -m pytest tests -q -p no:cacheprovider --ignore=tests/e2e   # 286 passed
python -m playwright install chromium
python -m pytest tests/e2e -q -p no:cacheprovider                  # 32 passed
```

**No key? It still runs.** Without `GEMINI_API_KEY` the app serves the seeded
baseline: routing, the tide model, the gauge fallback, the sonar pipeline and
the judge demo all work, and the voice panel says the live model is not wired.
Nothing is faked as a live observation.

Docker:

```bash
docker build -t kochi-copilot .
docker run --rm -p 8080:8080 -e KOCHI_DEMO=1 -e GEMINI_API_KEY=your_key_here kochi-copilot
```

Known state at release:

- **Live Gemini is not verified.** No key was available on the build machine, so
  the Live voice path and the Flash OCR path are exercised against stubs and
  fallbacks, not the real model.
- **No public host yet.** The free hosts checked (Hugging Face Docker Spaces,
  Koyeb) now need a paid plan or a card, and this release ships from GitHub
  only. `render.yaml` is ready for a free Render web service when the repo has a
  host account.
- The judge film at `demo/kochi-tide-demo.mp4` is 1920×1080, silent, 88 seconds,
  with burned-in English subtitles, at 25 fps. A true 60 fps take needs a screen
  recorder on the demo laptop; `scripts/record_demo.py` drives the page.

## 9. Design: Swiss Maritime

The interface is a working harbour chart table. Paper `#F4F1EA`, ink `#101010`,
one hazard orange `#FF4500` (small hazard text uses `#b0350b` to pass contrast).
Monospace for every readout, sans only for name plates and commands. Hairline
rules, no gradients, no glass, no shadows, no emoji. Panels 1 to 12 stay in
order. The full rule list is in [CONTRIBUTING.md](CONTRIBUTING.md).

## 10. Legal and privacy

- [LICENSE](LICENSE) - MIT, Copyright 2026 Savio Chacko Xavier / Team Vembanad
  HydroLabs.
- [DISCLAIMER.md](DISCLAIMER.md) - forecasts, sonar and the twin are
  decision-support aids. They do not replace Kerala SDMA, DDMA or IMD orders.
- [SECURITY.md](SECURITY.md) - how to report a problem, and the privacy promise:
  no raw voice or ambient audio is kept, and the FFT runs on your device.

No key or token is committed. `.env` is ignored; `.env.example` holds
placeholders only.
