# Security

## Report a bug or a leak

Do not open a public issue for a security problem.

1. Open a private report at
   <https://github.com/saviochackoxavier-tech/kochi-monsoon-voice-copilot/security/advisories/new>,
   or mail the maintainer listed on the GitHub profile.
2. Say what you found, how to reproduce it, and which version or commit you
   tested.
3. We reply within 7 days and agree a fix date with you.

Please do not test against a live deployment with real traffic, and do not
upload other people's audio or images while testing.

## Privacy promise

The app is built so that the sensitive parts stay on the phone.

| Data | Where it goes |
| --- | --- |
| Raw microphone audio | Never stored. The voice stream is relayed to the Gemini Live API only while the microphone is on, and is not written to disk. |
| Ambient sound (rain, sonar chirp) | Analysed **on the device**. The FFT runs in the browser (`frontend/acoustic.js`). Only the feature numbers (rain index, flatness, pressure delta) leave the device. |
| Camera frames | Never stored. A frame is sent to Gemini Flash for staff-gauge OCR and is not written to disk or a database. Only the reading in centimetres is kept. |
| Sonar ping | Never stored. The echo summary (range, confidence) is kept; the waveform is not. |
| Location | Used to check a flood report against the chart area. Reports are kept with the coordinates you submit only. |

There is no analytics service, no ad network and no third-party tracker in the
frontend.

## Secrets

- No API key or token is committed. `.env` is ignored by git.
- `.env.example` holds names and placeholder text only.
- Set `GEMINI_API_KEY` in your own environment or `.env`, never in a file git
  tracks.
- Production deployments should also set `KOCHI_WEBHOOK_SECRET` and
  `KOCHI_ADMIN_TOKEN`; the server logs a warning when they are missing.
