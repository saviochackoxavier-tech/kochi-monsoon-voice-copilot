# Judge demo video

File: `kochi-demo-1080p60.mp4` - 90 seconds, 1920x1080, 60 fps, silent, English
subtitles burned in.

This take replaces the earlier film. It was recorded from the fixed app, so the
civic brief page shows the same advisory and route as the chart.

## How it was recorded

- The app ran on one laptop with `KOCHI_DEMO=1`, `KOCHI_SIMULATION=1` and no
  `GEMINI_API_KEY`. The live voice model was not available.
- Chromium ran headless through Playwright at 1920x1080. The page clock was
  paused, then moved forward 1/60 s at a time with one frame captured per step,
  so the film has real 60 fps motion.
- The built-in **[JUDGE DEMO]** button drove the run. Recorder-only changes,
  no app code: the demo panel is hidden because the film carries its own
  subtitle plates, smooth scrolling becomes an instant jump, and the route is
  plotted once at 1.2 s so the chart is not blank before the detour step.
- `ffmpeg` made the H.264 file, added the subtitle plates, the "DEMO
  TELEMETRY" tag over the synthetic steps and the "Vembanad HydroLabs"
  watermark.
- No mouse cursor is drawn in this take.
- The "DEGRADED - CACHED READINGS" banner is real. The tide upstream feed
  failed on the recording machine.

## Scenes

| Film time | On screen |
| --- | --- |
| 0-7 s | Chart, Edappally to Thevara, EV scooter, route plotted |
| 7-16 s | Demo step: EV scooter, 150 mm wading limit |
| 16-30 s | Demo step: Mullassery canal backflow, tide 1.26 m |
| 28-43 s | Panels 07 to 12 and the fallback timetables |
| 30-44 s | Demo step: staff gauge 24 cm, above the scooter limit |
| 43-59 s | Chart: hydro-clearance detour, 29 min advised, MG Road flooded |
| 59-71 s | Timetables; demo step: KSRTC and Water Metro |
| 71-78 s | Demo step: digital twin plays to T+45 |
| 78-82 s | Chart holds the detour |
| 82-88 s | Generated PDF page (recording overlay) |
| 88-90 s | End card (recording overlay) |

The steps are the built-in 90 second script. The capture moved the page clock
16.33 ms per frame instead of 16.67 ms, so each scripted step lands up to 1.8 s
later than its script time. The captions follow what is on screen.

## What is real

The chart, the tide and backflow model, the hydro-clearance router, the gauge
ingest path, the digital twin and the civic brief endpoint. The advisory line,
the corridor, the journey time and the twin crest all come from the server.

## What is demo data

- **Canal backflow, 16-30 s.** A demo step injects tide 1.26 m, rain 96 mm in
  24 h, intensity 18 mm/h and 340 mm of canal backflow. The "DEMO TELEMETRY"
  tag is on screen from 16 s to 45 s.
- **Staff gauge, 30-44 s.** No camera stream and no Vision key were present. A
  24 cm reading goes through the app's QA gauge ingest. Panel 10 itself says
  "VISION KEY MISSING - QA GAUGE INGEST ONLY".
- **Voice and sonar.** This take does not run the voice session or the sonar
  chirp. Panels 07 and 11 are visible in the instrument scene and stay idle.
- **Brief, 82-88 s.** The PDF plate is real output from `/api/v1/brief/pdf` for
  Edappally to Thevara, EV scooter, amphibious on. It was fetched during the
  take at 79.5 s, right after the chart re-plotted at 78.5 s. It reports what
  the chart reports: HYDRO-CLEARANCE DETOUR ACTIVE, 29.0 min advised and
  25.0 min direct, corridor Edappally > Kaloor > Marine Drive > Thevara, with
  MG Road and South Railway Station flooded. The brief ID and issue time on the
  page are from that fetch.
- The app's WhatsApp preview sits below the fold at 1080p, so the brief scene
  shows the PDF page instead.
- **End card, 88-90 s.** A recording overlay, not an app screen.
