# Contributing

Thanks for helping. This project is small and fast-moving. Keep changes tight.

## Run the tests

Backend (286 tests):

```bash
python -m venv .venv
.venv/Scripts/activate           # Windows
pip install -r requirements.txt
python -m pytest tests -q -p no:cacheprovider --ignore=tests/e2e
```

Browser tests (32 Playwright journeys, about 2 minutes):

```bash
python -m playwright install chromium
python -m pytest tests/e2e -q -p no:cacheprovider
```

Both suites must pass before you open a pull request. If a test fails only on
your machine, say so in the pull request and paste the error.

## Code rules

- Python 3.13, standard library first. `fastapi`, `httpx`, `reportlab` and
  `playwright` are the only heavy dependencies, and each one has a reason.
- No new dependency without a note in the pull request that says what it buys.
- Every endpoint that touches an upstream must keep the circuit breaker, the
  cache and the timeout budget.
- Never log audio, images or keys.

## Swiss Maritime UI rules

The interface is a navigation chart table, not a dashboard.

1. **Paper and ink only.** Background `#F4F1EA`. Text `#101010`. One accent,
   hazard orange `#FF4500`. Small hazard text uses `#b0350b` so it passes
   contrast on paper.
2. **Type has one voice.** The page is set in monospace. Sans is used only for
   the chart's name plates and commands. Use the `--fs-1` … `--fs-7` scale and
   the `--sp-1` … `--sp-6` spacing scale. No other sizes.
3. **Hairlines, not shadows.** 1 px rules, no gradients, no glass, no blur, no
   floating cards.
4. **No emoji icons, no centred-everything, no fake insight copy.** A label
   says what the number is. Nothing says "AI-powered insight".
5. **One accent means one accent.** Orange marks hazard, water depth over the
   limit, and the primary action. Nothing else.
6. Panels 1 to 12 keep their numbers and their order.
7. Screenshot both sizes (1440×900 and 390×844) for a UI pull request, and run
   the visual audit test.

## Commit messages

Short imperative subject, then one or two sentences that say why:

```
fix: keep the sluice bar in monospace

The bar is a readout, not prose. The sans font broke the chart voice and the
visual audit test.
```
