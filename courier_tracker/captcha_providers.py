"""Session / captcha providers: Shree Tirupati (ASP.NET postback),
DTDC and Blue Dart (captcha-gated, human-in-the-loop).

DTDC flow (from their public tracking page JS):
  GET  /wp-json/custom/v1/generate-captcha?t=...        -> {k, i} (image is
       AES-256-GCM encrypted, key hard-coded in their public JS file
       dtdc-captcha-crypto.js - reproduced here, env-overridable)
  POST /wp-json/custom/v1/captcha/validate {captchaKey, captchaValue} -> {token}
  POST /wp-json/custom/v1/tracking/pull-details {trackNumbers:[...]}
       header X-DTDC-Track-Token: <token>               -> {redirect, payload}
  POST https://www.dtdc.com/trackshipment  form d=<payload>  -> result HTML

Blue Dart flow (Liferay TrackDart portlet):
  GET  https://www.bluedart.com/tracking                 (session cookies,
       p_auth + per-instance namespace + submit/validate URLs in the page)
  GET  ...&cmd=loadCaptchaURL&<rand>                     -> captcha PNG
  POST ...&cmd=validateCaptcha {<ns>captchaText: text}   -> {message, captchaToken}
  POST <innerTrackdartsubmitURL>&<ns>trackingNo=<awb>&<ns>selectedVal=0
       body incl. <ns>captchaToken                       -> result HTML
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import time

import requests
from bs4 import BeautifulSoup

from .core import Event, Shipment, clean_awb
from .providers import TIMEOUT, UA, _error, _not_found


def _session():
    s = requests.Session()
    s.headers.update(UA)
    return s


def _bd_session():
    """Blue Dart's edge (F5) drops plain `requests` POSTs (RemoteDisconnected
    on the tracking submit) while a real Chrome browser succeeds - verified
    2026-12-16. Chrome TLS/header impersonation via curl_cffi fixes it;
    falls back to plain requests if curl_cffi is unavailable."""
    try:
        from curl_cffi import requests as _creq

        return _creq.Session(impersonate="chrome")
    except Exception:
        return _session()


# ---------------------------------------------------------- captcha sessions
_sessions: dict[str, dict] = {}


def _new_session(kind: str, data: dict) -> str:
    cid = secrets.token_urlsafe(18)
    data.update(kind=kind, created=time.time())
    _sessions[cid] = data
    return cid


def _get_session(cid: str, kind: str):
    s = _sessions.get(cid)
    if not s or s.get("kind") != kind or time.time() - s["created"] > 600:
        raise ValueError("captcha session expired - please request a fresh captcha")
    return s


def try_ocr(png: bytes) -> str:
    """Optional EasyOCR assist (COURIER_OCR=1). Off by default: slow first run."""
    if os.environ.get("COURIER_OCR") != "1":
        return ""
    try:
        import io

        import easyocr  # type: ignore
        from PIL import Image  # type: ignore

        img = Image.open(io.BytesIO(png)).convert("RGB")
        res = easyocr.Reader(["en"], gpu=False, verbose=False).readtext(
            np_img(img) if False else __import__("numpy").array(img), detail=0
        )
        return re.sub(r"[^A-Za-z0-9]", "", "".join(res)).upper()
    except Exception:
        return ""


def np_img(x):  # never used (kept tiny)
    return x


# ---------------------------------------------------------- Tirupati
DATEISH = re.compile(
    r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{4})",
    re.I,
)


def _html_events(html: str) -> tuple[list[Event], str]:
    soup = BeautifulSoup(html, "html.parser")
    events, texts = [], []
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        cells = [c for c in cells if c]
        if len(cells) >= 2:
            texts.append(cells)
    _HEADER = (
        "pickup date",
        "date of delivery",
        "time of delivery",
        "status",
        "from",
        "to",
        "recipient",
        "reference no",
    )
    for cells in texts:
        joined = " | ".join(cells)
        if cells[0].lower() in _HEADER:
            continue
        if DATEISH.search(joined):
            # Blue Dart scan rows: Location | Status | Date | Time
            if len(cells) >= 4 and DATEISH.search(cells[2]):
                events.append(
                    Event(
                        time=f"{cells[2]} {cells[3]}".strip(),
                        location=cells[0],
                        status=cells[1],
                    )
                )
            else:
                events.append(Event(time=cells[0], status=cells[-1], detail=joined))
    return events, " ".join(" | ".join(c) for c in texts)


def _tirupati_parse_detail(html: str, awb: str, url: str) -> Shipment:
    """Frm_DocTrackWeb.aspx: Booking Detail (label:value rows) + Tracking
    Detail STATUS rows like 'Delivered On Dated 28-04-26 By LUDHIANA -HUB'."""
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    statuses = []
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        cells = [c for c in cells if c]
        if len(cells) == 2 and cells[0].endswith(":"):
            fields[cells[0].rstrip(":").strip().lower()] = cells[1]
        if cells and cells[0].upper() == "STATUS" and len(cells) >= 2:
            statuses.append(cells[1])
    # Invalid AWBs still render a detail shell with blank booking fields
    if not fields.get("doc no.") or not statuses or not fields.get("from center"):
        return _not_found("tirupati", awb, raw={"final_url": url, "fields": fields})
    events = []
    for raw_status in statuses:
        m = re.search(
            r"(?P<st>.+?)\s+(?:On\s+)?Dated\s+(?P<dt>\S+(?:\s+-\s+\S+)?)\s+By\s+(?P<loc>.+?)(?:\s+For Any Query|$)",
            raw_status,
        )
        if m:
            events.append(
                Event(
                    time=m.group("dt").strip(),
                    status=m.group("st").strip(" -"),
                    location=m.group("loc").strip(),
                )
            )
        else:
            events.append(Event(status=raw_status))
    status_text = statuses[0]
    m = re.match(r"(.+?)\s+On\s+Dated", status_text)
    status = m.group(1).strip() if m else status_text
    return Shipment(
        awb=awb,
        courier="tirupati",
        found=True,
        status=status,
        origin=fields.get("from center", ""),
        destination=fields.get("to center", ""),
        booked_at=fields.get("date/time", ""),
        consignee=fields.get("consignee", ""),
        delivered_at=events[0].time if events and "deliver" in status.lower() else "",
        events=events,
        official_url=url,
        raw={"final_url": url},
    )


def track_tirupati(awb: str) -> Shipment:
    awb = clean_awb(awb)
    try:
        s = _session()
        base = "https://www.shreetirupaticourier.net"
        r = s.get(f"{base}/TopHeader.aspx", timeout=TIMEOUT)
        soup = BeautifulSoup(r.text, "html.parser")
        form = {"trackingno": awb, "btnTrack": "Go", "networksearch": ""}
        for inp in soup.find_all("input", attrs={"type": "hidden"}):
            if inp.get("name"):
                form[inp["name"]] = inp.get("value", "")
        r2 = s.post(
            f"{base}/TopHeader.aspx",
            data=form,
            headers={"Referer": f"{base}/"},
            timeout=TIMEOUT,
        )
        # Frm_DocList.aspx is only an AWB list; each AWB links to its detail page
        soup2 = BeautifulSoup(r2.text, "html.parser")
        link = soup2.find("a", href=re.compile(r"Frm_DocTrackWeb\.aspx\?docno="))
        if not link:
            return _not_found("tirupati", awb, raw={"final_url": r2.url})
        href = link["href"]
        detail_url = href if href.startswith("http") else f"{base}/{href.lstrip('/')}"
        r3 = s.get(detail_url, headers={"Referer": r2.url}, timeout=TIMEOUT)
    except Exception as e:
        return _error("tirupati", awb, e)
    return _tirupati_parse_detail(r3.text, awb, r3.url)


# ---------------------------------------------------------- DTDC
DTDC_CAPTCHA_KEY = os.environ.get(
    "DTDC_CAPTCHA_KEY", "TlY5pUTfHG1cec/Ei4XNJNQb1tpoTvUx+9lqENUXegY="
)  # in their public JS


def _dtdc_decrypt(payload_b64: str, key_b64: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw = base64.b64decode(payload_b64)
    return AESGCM(base64.b64decode(key_b64)).decrypt(raw[:12], raw[12:], None)


def start_dtdc_captcha() -> tuple[str, bytes]:
    s = _session()
    r = s.get(
        f"https://www.dtdc.com/wp-json/custom/v1/generate-captcha?t={int(time.time() * 1000)}",
        headers={"Cache-Control": "no-store"},
        timeout=TIMEOUT,
    )
    parts = json.loads(base64.b64decode(r.json()["data"]))
    png = _dtdc_decrypt(parts["i"], DTDC_CAPTCHA_KEY)
    cid = _new_session("dtdc", {"session": s, "key": parts["k"], "png": png})
    return cid, png


def track_dtdc(
    awb: str, captcha_id: str | None = None, captcha_text: str = ""
) -> Shipment:
    awb = clean_awb(awb)
    if not captcha_id:
        return Shipment(
            awb=awb,
            courier="dtdc",
            found=False,
            status="Captcha required",
            status_category="captcha_required",
            error="DTDC requires a captcha. POST /api/captcha/dtdc, then re-track with captcha_id + captcha_text.",
        )
    try:
        sess = _get_session(captcha_id, "dtdc")
        s: requests.Session = sess["session"]
        h = {
            "Content-Type": "application/json",
            "Origin": "https://www.dtdc.com",
            "Referer": "https://www.dtdc.com/track-your-shipment/",
        }
        r = s.post(
            "https://www.dtdc.com/wp-json/custom/v1/captcha/validate",
            data=json.dumps({"captchaKey": sess["key"], "captchaValue": captcha_text}),
            headers=h,
            timeout=TIMEOUT,
        )
        v = r.json()
        if not v.get("success") or not v.get("token"):
            return Shipment(
                awb=awb,
                courier="dtdc",
                found=False,
                status="Wrong captcha",
                status_category="captcha_required",
                error=v.get("message", "captcha validation failed"),
            )
        h["X-DTDC-Track-Token"] = v["token"]
        r = s.post(
            "https://www.dtdc.com/wp-json/custom/v1/tracking/pull-details",
            data=json.dumps({"trackNumbers": [awb]}),
            headers=h,
            timeout=TIMEOUT,
        )
        pull = r.json()
        if not pull.get("success"):
            return _not_found("dtdc", awb, raw=pull)
        r2 = s.post(
            pull.get("redirect") or "https://www.dtdc.com/trackshipment",
            data={"d": pull.get("payload", "")},
            headers={
                "Origin": "https://www.dtdc.com",
                "Referer": "https://www.dtdc.com/track-your-shipment/",
            },
            timeout=TIMEOUT,
        )
        html = r2.text
    except ValueError as e:
        return _error("dtdc", awb, e)
    except Exception as e:
        return _error("dtdc", awb, e)
    events, text = _html_events(html)
    if (
        "shipment details not found" in text.lower()
        or "details not found" in text.lower()
    ):
        return _not_found("dtdc", awb, raw={"text": text[:1500]})
    if not events and awb not in text:
        return _not_found("dtdc", awb, raw={"text": text[:1500]})
    return Shipment(
        awb=awb,
        courier="dtdc",
        found=bool(events) or awb in text,
        status=(events[0].status if events else "See official page"),
        events=events,
        official_url="https://www.dtdc.com/track-your-shipment/",
        raw={"html_len": len(html), "text": text[:3000]},
    )


# ---------------------------------------------------------- Blue Dart
BD_NS = "_innertrackdartportlet_WAR_Track_Dartportlet_INSTANCE_locationportlet_"


def start_bluedart_captcha() -> tuple[str, bytes]:
    s = _bd_session()
    r = s.get("https://www.bluedart.com/tracking", timeout=TIMEOUT)
    html = r.text
    submit = re.search(r"var innerTrackdartsubmitURL\s*=\s*'([^']+)'", html)
    validate = re.search(r"var validateInnerDartCaptcha\s*=\s*'([^']+)'", html)
    loadcap = re.search(r"var loadInnerDartCaptchaURL\s*=\s*'([^']+)'", html)
    ns_m = re.search(r'id="innerNamespace"[^>]*value="([^"]+)"', html) or re.search(
        r'value="([^"]+)"[^>]*id="innerNamespace"', html, re.S
    )
    ns = ns_m.group(1) if ns_m else BD_NS
    if not ns.endswith("_"):
        ns += "_"
    cap_url = (
        loadcap.group(1)
        if loadcap
        else "https://www.bluedart.com/web/guest/tracking?p_p_id=innertrackdartportlet_WAR_Track_Dartportlet_INSTANCE_locationportlet&p_p_lifecycle=2&p_p_state=normal&p_p_mode=view&p_p_cacheability=cacheLevelPage&_innertrackdartportlet_WAR_Track_Dartportlet_INSTANCE_locationportlet_cmd=loadCaptchaURL"
    )
    img = s.get(
        cap_url + f"&{secrets.randbelow(10**9)}",
        headers={"Referer": "https://www.bluedart.com/tracking"},
        timeout=TIMEOUT,
    ).content
    # hidden form fields of targetInner (formDate etc.)
    fields = {}
    soup = BeautifulSoup(html, "html.parser")
    form = soup.find("form", attrs={"id": re.compile(r"targetInner")}) or soup.find(
        "form", attrs={"name": re.compile(r"targetInner")}
    )
    if form:
        for inp in form.find_all("input"):
            if inp.get("name") and inp.get("type") == "hidden":
                fields[inp["name"]] = inp.get("value", "")
    cid = _new_session(
        "bluedart",
        {
            "session": s,
            "ns": ns,
            "submit": submit.group(1) if submit else "",
            "validate": validate.group(1) if validate else "",
            "fields": fields,
            "png": img,
        },
    )
    return cid, img


def track_bluedart(
    awb: str, captcha_id: str | None = None, captcha_text: str = ""
) -> Shipment:
    awb = clean_awb(awb)
    if not captcha_id:
        return Shipment(
            awb=awb,
            courier="bluedart",
            found=False,
            status="Captcha required",
            status_category="captcha_required",
            error="Blue Dart requires a captcha. POST /api/captcha/bluedart, then re-track with captcha_id + captcha_text.",
        )
    try:
        sess = _get_session(captcha_id, "bluedart")
        s: requests.Session = sess["session"]
        ns = sess["ns"]
        r = s.post(
            sess["validate"],
            data={ns + "captchaText": captcha_text},
            headers={"Referer": "https://www.bluedart.com/tracking"},
            timeout=TIMEOUT,
        )
        v = r.json()
        if not v.get("message"):
            return Shipment(
                awb=awb,
                courier="bluedart",
                found=False,
                status="Wrong captcha",
                status_category="captcha_required",
                error=str(v)[:300],
            )
        token = v.get("captchaToken", "")
        body = dict(sess.get("fields") or {})
        body[ns + "captchaToken"] = token
        body[ns + "captchaText"] = ""
        body["trackingNos"] = awb
        body["radioBtn"] = "0"
        url = sess["submit"] + f"&{ns}trackingNo={awb}&{ns}selectedVal=0"
        r2 = None
        for _attempt in range(3):
            try:
                r2 = s.post(
                    url,
                    data=body,
                    headers={"Referer": "https://www.bluedart.com/tracking"},
                    timeout=TIMEOUT,
                )
                break
            except requests.ConnectionError:
                time.sleep(2)
        html = r2.text
    except ValueError as e:
        return _error("bluedart", awb, e)
    except Exception as e:
        return _error("bluedart", awb, e)
    events, text = _html_events(html)
    if awb not in text and not events:
        return _not_found("bluedart", awb, raw={"text": text[:1500]})

    def field(label):
        m = re.search(re.escape(label) + r"\s*\|\s*([^|]+)", text)
        if not m:
            return ""
        v = m.group(1).strip()
        for nxt in (
            "Pickup Date",
            "Date of Delivery",
            "Time of Delivery",
            "Reference No",
            "Status",
            "From",
            "To",
            "Recipient",
            "Location",
        ):
            if nxt in v:
                v = v.split(nxt)[0].strip(" |")
        return v

    status = field("Status") or (events[0].status if events else "See official page")
    return Shipment(
        awb=awb,
        courier="bluedart",
        found=bool(events) or awb in text,
        status=status,
        origin=field("From"),
        destination=field("To"),
        booked_at=field("Pickup Date"),
        delivered_at=field("Date of Delivery"),
        consignee=field("Recipient"),
        events=events,
        raw={"html_len": len(html), "text": text[:3000]},
    )


CAPTCHA_STARTERS = {"dtdc": start_dtdc_captcha, "bluedart": start_bluedart_captcha}
CAPTCHA_TRACKERS = {"dtdc": track_dtdc, "bluedart": track_bluedart}
PROVIDERS_CAPTCHA = {"tirupati": track_tirupati}
