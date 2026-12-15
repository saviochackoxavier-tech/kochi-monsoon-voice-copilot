# Kochi Monsoon Voice Co-Pilot

**A voice-first flood router for Kochi riders.** You ask in the rain, in English,
Malayalam or Manglish. The app answers with a dry road, a Water Metro leg, or
"do not go".

**Team:** Vembanad HydroLabs · Savio Chacko Xavier (solo build)

---

## 1. The problem

Kochi floods from two sides at once. Monsoon rain falls on the city, and a high
tide in the Vembanad backwaters pushes water back up the canals. When the
Mullassery and TP Canal sluice gates lock, storm water has nowhere to go. The
roads become a shallow sea in about one hour.

A normal map fails in four ways:

- **It draws rain only.** It calls MG Road passable while the gates are shut and
  the canal is rising. This app models the gate state and the canal backflow.
- **One "flooded" pin cannot serve every vehicle.** 150 mm of water drowns an EV
  scooter. A 550 mm SUV goes through the same water.
- **You cannot tap a wet screen with a helmet on.** Voice is the only input that
  works in the rain.
- **The network dies when you need it most.** The app keeps an offline snapshot
  and a phone-to-phone relay.

The app answers one question: **can I get there, in this vehicle, right now?**

## 2. Who uses it

| User | What they need |
| --- | --- |
| EV scooter and two-wheeler riders | A wading limit in millimetres, not a colour on a map. 150 mm can short a battery pack. |
| Auto rickshaw and KSRTC bus drivers | Which corridors are still open, and when the next gate lock starts. |
| Delivery fleets (Zomato, Swiggy, courier) | A safe stop order per rider, and a printable log for the shift. |
| Water Metro commuters | A boat leg joined to a dry feeder road, so the trip does not end at the jetty. |
| Kochi Municipal Corporation, Ernakulam DDMA | One civic brief per event: route, tide, rain, ward, PDF and WhatsApp text. |

## 3. Links

| What | Where |
| --- | --- |
| Code | <https://github.com/saviochackoxavier-tech/kochi-monsoon-voice-copilot> |
| 90 second demo film | [docs/demo/kochi-demo-1080p60.mp4](demo/kochi-demo-1080p60.mp4) |
| How the film was recorded, and what is synthetic | [docs/demo/README.md](demo/README.md) |
| Run it | [Quickstart](../README.md#10-quickstart) in the root README |

**There is no public host.** The free hosts that were checked need a paid plan
or a card, so this release runs from GitHub on your own machine. It needs no
Gemini key to start: with no key the app serves a seeded tide baseline, and the
voice panel says the live model is not wired.

## 4. Architecture

A FastAPI service serves a build-free PWA. The browser does the map, the sonar
correlation and the offline cache. The server owns the water model, the router,
the brief and the Gemini sessions.

```mermaid
flowchart LR
    subgraph Client["PWA - frontend/"]
        UI[Chart table<br/>panels 1-12]
        Voice[voice.js<br/>Live WebSocket]
        Sonar[sonar.js<br/>17-19 kHz chirp]
        Acoustic[acoustic.js<br/>FFT on device]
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
    Sonar --> API
    Acoustic --> API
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

How one question moves through the app:

1. The rider speaks or types an origin, a destination and a vehicle.
2. `tide.py` builds the water state: tide at Cochin Port, 24 hour rain,
   intensity, the sluice gate countdown and the canal backflow.
3. `routing.py` weights every edge by modelled depth against the wading limit
   of that vehicle, and searches for a dry path. It may mix a road, a Water
   Metro leg and a bus leg.
4. `twin.py` projects the crest forward 45 minutes in 5 minute steps, so the
   rider can see the next hour.
5. The same snapshot feeds `hazard_brief/`, which writes a ReportLab PDF, and
   the WhatsApp text. Both take the vehicle and the live backflow, so the PDF
   cannot disagree with the chart at the same moment.

Key files: `app/main.py` (routes, WebSocket bridge), `app/routing.py`
(hydro-clearance search), `app/tide.py` (tide, rain, gates),
`app/services/brief_service.py` (civic brief), `frontend/app.js` (chart),
`frontend/demo.js` (90 second walkthrough).

## 5. Tests

Measured on the build machine on 15 December 2026:

```
python -m pytest tests -q -p no:cacheprovider --ignore=tests/e2e   # 289 passed
python -m pytest tests/e2e -q -p no:cacheprovider                  # 32 passed
```

**289 backend tests and 32 browser tests, 321 in total.** The browser tests run
Playwright on a real server: the chart, the modal, the offline squall mode, the
voice path, the sonar path, the twin, and a visual audit at 1440x900 and
390x844. The visual audit checks the palette, the type, clipping, overlap,
horizontal overflow and that two screenshots of the same frame are identical.

The tests are not decoration. They caught the brief bug: the PDF said "DIRECT
CORRIDOR OPEN" while the chart at the same second showed a detour. The brief
now takes the same vehicle, amphibious flag and backflow as the chart, and a
test compares the two.

## 6. Limits

These are open gaps, written as they are:

- **The live Gemini paths are not verified.** No key was on the build machine.
  The Live voice session and the Flash gauge OCR run against stubs and
  fallbacks. The typed-command tool path is real; the audio session is not.
- **No public host.** `render.yaml` is ready for a free Render service, but no
  host account exists yet. Run it locally.
- **Ten places are on the chart.** Edappally, Kaloor, MG Road, South Railway
  Station, Marine Drive, Thevara, Vyttila, Kundannoor, Fort Kochi, Kakkanad.
  Aluva and High Court are not covered and fail as "not a charted node".
- **The page text is English only.** Malayalam and Manglish live in the voice
  channel. The page itself has no Malayalam text.
- **The sonar refuses quiet echoes.** A small pothole at walking distance falls
  under the noise floor. It was tuned on synthetic echoes, not on a phone in
  the rain.
- **The user test is simulated.** Ten scripted profiles ran the real app; they
  are not real people. 25 of 30 tasks passed. A round with real riders is still
  open.
- **The film has synthetic moments.** The canal backflow and the 24 cm gauge
  reading come from the demo's own server steps (tagged DEMO TELEMETRY on
  screen), and the gauge goes through the QA ingest. This take does not run the
  voice session or the sonar chirp. The PDF page is real output from
  `/api/v1/brief/pdf`, fetched during the take from the same state, so it shows
  the same detour as the chart. [docs/demo/README.md](demo/README.md) lists
  each scene.
- **The 60 fps film is not a screen recording.** Headless Chromium advanced the
  page clock 1/60 s at a time and captured one frame per step.

## 7. Team

**Vembanad HydroLabs** is one person: **Savio Chacko Xavier**. Design, frontend,
backend, water model, brief, film and tests.

Licence: MIT. See [LICENSE](../LICENSE). Safety note: the app is a
decision-support aid, not an order. See [DISCLAIMER.md](../DISCLAIMER.md).

## 8. Three stills from the demo film

**1. The chart after the detour.** Edappally to Thevara on an EV scooter, after
the canal backflow and the 24 cm gauge: the hydro-clearance detour, the hazard
vectors, the sluice countdown and the readings, on one sheet.
*(film 00:50)*

![Chart showing the hydro-clearance detour](submission/still-1-chart.jpg)

**2. The field instruments.** Panels 07 to 12: voice co-pilot, acoustic watch,
bucket brigade, gauge vision, hydro-sonar and the digital twin. The scene is on
the gauge step, so the screen carries a **DEMO TELEMETRY** tag.
*(film 00:35)*

![Panels 07 to 12 with the demo telemetry tag](submission/still-2-instruments.jpg)

**3. The civic brief.** The PDF that the same state produces: tide, rain,
route decision, hazard register and the fallback timetable. Its advisory and
corridor match the chart in still 1. *(film 01:25)*

![Generated civic hazard brief PDF](submission/still-3-brief.jpg)
