# Courier Tracker

One place to track AWBs across **Blue Dart, DTDC, Shree Maruti, Merchants
Courier, Shree Anjani, Shree Tirupati and SkyKing**. Paste a single AWB —
or a whole WhatsApp/chat dump — and it routes each number to the right
courier service, then shows a normalised status + scan timeline.

## Run

```bash
pip install -r requirements.txt
python run.py            # http://127.0.0.1:8765
# or: uvicorn courier_tracker.app:app --port 8765
```

## Use

- **Web UI** (`/`): paste AWBs (chat messages work — courier names, `AWB:`
  lines, `-> Merchant courier` arrows and following name lines are parsed),
  pick *Auto-detect* or a specific courier, Track. Blue Dart / DTDC pop a
  captcha prompt (they require one; see below).
- **CLI**:
  ```bash
  python -m courier_tracker.cli track 26035200382777
  python -m courier_tracker.cli track 222901421 --courier merchants
  python -m courier_tracker.cli batch messages.txt
  python -m courier_tracker.cli captcha dtdc        # writes captcha.png + prints captcha_id
  python -m courier_tracker.cli track 124418355 --courier dtdc --captcha-id <id> --captcha-text <TEXT>
  ```
- **API**: `GET /api/health`, `GET /api/couriers`,
  `POST /api/track {awb, courier?, captcha_id?, captcha_text?, force?, include_raw?}`,
  `POST /api/batch {text}`, `POST /api/captcha/{dtdc|bluedart}`,
  `GET /api/shipments` (SQLite history/cache, 30 min).

## How each courier is tracked

| Courier | Official page | Behind the scenes | Captcha |
|---|---|---|---|
| Blue Dart | bluedart.com/tracking | Liferay TrackDart portlet POST (`intertrackAction`) | Yes |
| DTDC | dtdc.com/track-your-shipment | `wp-json/custom/v1/generate-captcha` → `captcha/validate` → `tracking/pull-details` → POST payload to `/trackshipment` | Yes |
| Shree Maruti | shreemaruti.com/track-shipment | `GET apis-hubops.innofulfill.com/tracking/v2/{awb}` (the API behind their tracking iframe) | No |
| Merchants Courier | merchantscourier.in/tracking.html | `POST cloud.merchantscourier.in/api/v1/Tracking/Tracking` (public demo creds their page uses; override with `MERCHANTS_USER`/`MERCHANTS_PASSWORD`) | No |
| Shree Anjani | shreeanjani.co.in/tracking | `GET api-customer.shreeanjani.co.in/public/awb/{awb}` | No |
| Shree Tirupati | shreetirupaticourier.net | ASP.NET postback to `TopHeader.aspx` → `Frm_DocList.aspx?docnos=…` result page | No |
| SkyKing | skyking.co/track | `GET live.skyking.co/api/Track/GetAPIKeyValue` → `ConsignmentMTrack_WebSite_AuthNew?cnote=…` | No |

**Auto-routing** (no courier given): AWB shape decides the order —
14-digit → Shree Maruti, 11-digit starting `9` → Blue Dart, 12-digit →
Tirupati, 9-digit → Merchants/DTDC/SkyKing, 10-digit → DTDC/Anjani/…
Unlocked couriers are tried first; if only a captcha courier matches you
get `captcha_required` and the UI asks for the captcha. An explicit
courier (dropdown / `--courier` / named in the pasted text) always wins.

**Captcha flow** (DTDC, Blue Dart): `POST /api/captcha/<courier>` opens an
upstream session and returns the captcha image + `captcha_id`; re-track
with that id + the typed text. DTDC's captcha PNG is AES-GCM-encrypted —
we decrypt it with the key published in DTDC's own JS
(`DTDC_CAPTCHA_KEY` env to override). Optional EasyOCR pre-fill:
`COURIER_OCR=1 pip install easyocr Pillow`.

## Verified live (all 7 couriers, positive responses)

- `26035200382777` (Shree Maruti) → **Delivered**, full HubOps timeline + POD link.
- `90749918803` (Blue Dart) → **Shipment Delivered** 27 Nov 2026, New Delhi → Ahmedabad, 10 scans.
- `222901421` → **Delivered on Merchants Courier** (SkyKing has no record — retrack there, as noted).
- `1572408313` (Shree Anjani) → **DELIVERED ON 18/11/2026**, Mumbai-Malad (West) → Baroda, scans.
- `316900031848` + `186300128228` (Shree Tirupati) → **Delivered** (detail page parsed: booking + status rows).
- `445662077` / `700038149` (SkyKing) → issued-branch confirmed (their scan endpoint returns `[]` for these; provider falls back to issue-branch + last-tracked info).
- `3010994372`, `124418355` (DTDC) → DTDC itself answers *"Shipment Details Not Found"* for both (captcha flow verified end-to-end; numbers may be expired/mis-copied).
- `9074998` (Blue Dart, "Ganga fashion") → only 7 digits; Blue Dart AWBs are 11 — likely truncated in the chat.

## Refresh & export

- `POST /api/refresh-active` (UI: "↻ Refresh active", CLI: `refresh`): re-tracks stored
  non-terminal shipments (captcha couriers skipped) and reports status changes.
- Set `REFRESH_INTERVAL_HOURS=6` to auto-refresh in the background.
- `GET /api/export.csv` (UI: "⬇ CSV export"): all tracked shipments as CSV.

## Layout

```
courier_tracker/
  core.py              normalised Shipment, status categories, AWB detection,
                       WhatsApp-batch parser, SQLite store
  providers.py         Merchants, Anjani, Shree Maruti (HubOps), SkyKing
  captcha_providers.py Tirupati, DTDC, Blue Dart (+ captcha sessions/OCR)
  service.py           routing (explicit > AWB shape), caching, try-all
  app.py  ui.html      FastAPI JSON API + single-page UI
  cli.py               command line
tests/test_all.py      offline tests (run: python tests/test_all.py)
run.py
```
