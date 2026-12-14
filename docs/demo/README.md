# Judge demo video

File: `kochi-demo-1080p60.mp4` - 90 seconds, 1920x1080, 60 fps, silent, English
subtitles burned in.

## How it was recorded

- The app ran on one laptop with `KOCHI_DEMO=1`, `KOCHI_SIMULATION=1` and no
  `GEMINI_API_KEY`. The live voice model was not available.
- Chromium ran headless through Playwright at 1920x1080. The page clock was
  moved forward 1/60 s at a time and one frame was captured per step.
- `ffmpeg` made the H.264 file, added the subtitle plates and the
  "Vembanad HydroLabs" watermark.
- Two recorder-only additions did not change app code: a drawn mouse cursor,
  and a Malayalam font so the voice panel text is readable.
- The "DEGRADED - CACHED READINGS" banner is real. The tide upstream feed
  failed on the recording machine.

## What is real

These parts are the running app with the real server: the chart, the tide and
backflow model, the hydro-clearance router, the digital twin, and the civic
brief endpoint.

## What is demo data

- **Voice, 8-24 s.** No Gemini key was present. The typed Manglish command went
  to the local tool mode, which parsed it and called the routing tool. The
  subtitle says "Simulated voice session - local tool mode".
- **Sonar, 52-64 s.** The microphone was blocked in headless Chromium, so the
  chirp could not run. The two echoes (0.62 m pothole, 0.84 m manhole) were
  sent to the app's own observation endpoint with synthetic values, and the
  panel shows the real server reply. A "DEMO TELEMETRY" tag is on screen for
  the whole scene.
- **Gauge, 38-52 s.** No camera stream and no Vision key were present. A 24 cm
  reading was sent through the app's QA gauge ingest. The panel itself shows
  "VISION KEY MISSING - QA GAUGE INGEST ONLY".
- **Brief, 81-85 s.** The PDF shown is real output from
  `/api/v1/brief/pdf`, generated separately by replaying the same demo steps.
  It is not the download from the take, so the brief number and time differ.
  Its route line differs from the chart in this film: the film was recorded
  before the brief took the vehicle and canal state from the chart. The app now
  passes both, so a new brief describes the route on screen.
- **End card, 85-90 s.** This is a recording overlay, not an app screen.
