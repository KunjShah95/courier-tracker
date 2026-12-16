"""Upstream providers (no-captcha ones). Each returns a normalised Shipment.

Merchants  POST https://cloud.merchantscourier.in/api/v1/Tracking/Tracking
           (public demo creds test1/test@123 are what their own tracking
            page uses; override via MERCHANTS_USER / MERCHANTS_PASSWORD)
Anjani     GET  https://api-customer.shreeanjani.co.in/public/awb/{awb}
Maruti     GET  https://apis-hubops.innofulfill.com/tracking/v2/{awb}
           (the API behind tracking.shreemaruti.com iframe)
SkyKing    GET  https://live.skyking.co/api/Track/GetAPIKeyValue   -> key
           GET  https://live.skyking.co/api/Track/ConsignmentMTrack_WebSite_AuthNew
                ?cnote={awb}&key=skm&Email=skm@flyking.co.in  (KeyValue header)
"""

from __future__ import annotations

import json
import os
import re

import requests

from .core import Event, Shipment, clean_awb

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
}
TIMEOUT = 30


def _session():
    s = requests.Session()
    s.headers.update(UA)
    return s


def _not_found(courier, awb, raw=None):
    return Shipment(
        awb=awb,
        courier=courier,
        found=False,
        status="Not found / no record on courier site",
        status_category="not_found",
        raw=raw,
    )


def _error(courier, awb, msg, raw=None):
    return Shipment(
        awb=awb,
        courier=courier,
        found=False,
        status="",
        status_category="error",
        error=str(msg)[:500],
        raw=raw,
    )


# ---------------------------------------------------------------- Merchants
def track_merchants(awb: str) -> Shipment:
    awb = clean_awb(awb)
    payload = {
        "UserID": os.environ.get("MERCHANTS_USER", "test1"),
        "Password": os.environ.get("MERCHANTS_PASSWORD", "test@123"),
        "AWBNo": awb,
        "Type": "A",
        "RequiredUrl": "yes",
        "ShowAllFields": "yes",
    }
    try:
        r = _session().post(
            "https://cloud.merchantscourier.in/api/v1/Tracking/Tracking",
            data=json.dumps(payload),
            headers={"Content-Type": "application/json"},
            timeout=TIMEOUT,
        )
        data = r.json()
    except Exception as e:
        return _error("merchants", awb, e)
    resp = data.get("Response") or {}
    if resp.get("ErrorDisc") != "Success" or not resp.get("Tracking"):
        return _not_found("merchants", awb, raw=data)
    t = resp["Tracking"][0]
    events = []
    for ev in resp.get("Events") or []:
        tm = ev.get("EventDate1") or ev.get("EventDate") or ""
        if ev.get("EventTime1"):
            tm = f"{tm} {ev['EventTime1']}".strip()
        events.append(
            Event(time=tm, location=ev.get("Location", ""), status=ev.get("Status", ""))
        )
    status = (t.get("Status") or "").title()
    return Shipment(
        awb=awb,
        courier="merchants",
        found=True,
        status=status,
        origin=t.get("Origin", ""),
        destination=t.get("Destination", ""),
        booked_at=t.get("BookingDate1") or t.get("BookingDate", ""),
        delivered_at=(t.get("DeliveryDate1") or t.get("DeliveryDate", ""))
        if "deliver" in status.lower()
        else "",
        consignee=t.get("Consignee", ""),
        shipper=t.get("Shipper_Name", ""),
        events=events,
        raw=data,
    )


# ---------------------------------------------------------------- Anjani
def track_anjani(awb: str) -> Shipment:
    awb = clean_awb(awb)
    try:
        r = _session().get(
            f"https://api-customer.shreeanjani.co.in/public/awb/{awb}", timeout=TIMEOUT
        )
        data = r.json()
    except Exception as e:
        return _error("anjani", awb, e)
    booking = ((data or {}).get("data") or {}).get("booking") or {}
    if not data.get("success") or not booking.get("status_name"):
        # API returns success+empty booking for numbers it does not know
        return _not_found("anjani", awb, raw=data)
    d = data["data"]
    events = []
    for tr in d.get("booking_tracking") or []:
        events.append(
            Event(
                time=tr.get("created_at", ""),
                status=tr.get("status_name", ""),
                location=tr.get("scanned_center_name")
                or tr.get("from_center_name", ""),
                detail=" -> ".join(
                    x
                    for x in [
                        tr.get("from_center_name", ""),
                        tr.get("to_center_name", ""),
                    ]
                    if x
                ),
            )
        )
    for drs in d.get("drs_list") or []:
        events.append(
            Event(
                time=drs.get("drs_date", ""),
                status=drs.get("reason_name", ""),
                location=drs.get("from_center_name", ""),
            )
        )
    events.sort(key=lambda e: e.time, reverse=True)
    return Shipment(
        awb=awb,
        courier="anjani",
        found=True,
        status=booking.get("status_name", ""),
        origin=booking.get("from_center_name", ""),
        destination=booking.get("to_center_name", ""),
        booked_at=booking.get("booking_date", ""),
        events=events,
        raw=data,
    )


# ---------------------------------------------------------------- Shree Maruti (HubOps)
def _maruti_place(loc) -> str:
    if not isinstance(loc, dict):
        return str(loc or "")
    return ", ".join(
        str(x) for x in [loc.get("city"), loc.get("state"), loc.get("pincode")] if x
    )


def track_maruti(awb: str) -> Shipment:
    awb = clean_awb(awb)
    try:
        r = _session().get(
            f"https://apis-hubops.innofulfill.com/tracking/v2/{awb}", timeout=TIMEOUT
        )
        data = r.json()
    except Exception as e:
        return _error("shree_maruti", awb, e)
    if not isinstance(data, dict) or not data.get("statuses"):
        return _not_found(
            "shree_maruti", awb, raw=data if isinstance(data, dict) else None
        )
    oi = data.get("orderInformation") or {}
    events = []
    for st in data.get("statuses") or []:
        events.append(
            Event(
                time=st.get("createdAt", ""),
                location=st.get("location", ""),
                status=st.get("subcategory") or st.get("status", ""),
                detail=st.get("status", ""),
            )
        )
    first = (data.get("statuses") or [{}])[0]
    status = (
        first.get("subcategory") or first.get("category") or first.get("status", "")
    )
    pod = (oi.get("pod_links") or [""])[0]
    sender = oi.get("senderDetails") or {}
    return Shipment(
        awb=awb,
        courier="shree_maruti",
        found=True,
        status=status,
        origin=_maruti_place(oi.get("sourceLocation")),
        destination=_maruti_place(oi.get("destinationLocation")),
        booked_at=oi.get("createdAt", ""),
        shipper=sender.get("sender_name", ""),
        pod_url=pod,
        official_url=f"https://tracking.shreemaruti.com/{awb}",
        events=events,
        raw=data,
    )


# ---------------------------------------------------------------- SkyKing
_sky_key = {"value": "", "at": 0.0}


def _skyking_key(s: requests.Session) -> str:
    import time

    if _sky_key["value"] and time.time() - _sky_key["at"] < 3600:
        return _sky_key["value"]
    r = s.get("https://live.skyking.co/api/Track/GetAPIKeyValue", timeout=TIMEOUT)
    key = (
        r.json()
        if r.headers.get("Content-Type", "").find("json") >= 0
        else r.text.strip().strip('"')
    )
    _sky_key.update(value=str(key), at=time.time())
    return _sky_key["value"]


def track_skyking(awb: str) -> Shipment:
    awb = clean_awb(awb)
    try:
        s = _session()
        key = _skyking_key(s)
        r = s.get(
            "https://live.skyking.co/api/Track/ConsignmentMTrack_WebSite_AuthNew",
            params={"cnote": awb, "key": "skm", "Email": "skm@flyking.co.in"},
            headers={"KeyValue": key, "Content-Type": "application/json"},
            timeout=TIMEOUT,
        )
        data = r.json()
    except Exception as e:
        return _error("skyking", awb, e)
    if not data:
        # Scan endpoint is empty for some issued numbers; their issue-branch
        # endpoint still confirms the consignment (verified on live samples).
        try:
            rb = s.get(
                "https://live.skyking.co/api/Track/GetConsignmentNo_IssueBranch",
                params={"cnote": awb},
                headers={"KeyValue": key},
                timeout=TIMEOUT,
            )
            issued = (
                rb.json()
                if isinstance(rb.json(), str)
                else str(rb.text).strip().strip('"')
            )
        except Exception:
            issued = ""
        m = re.search(
            r"Issued to\s+(.+?)\s+Branch on\s+(\d{2}/\d{2}/\d{4})", issued or ""
        )
        if m:
            ev = [
                Event(
                    time=m.group(2),
                    status="Consignment issued",
                    location=m.group(1).strip(),
                )
            ]
            try:
                rl = s.get(
                    "https://live.skyking.co/api/Track/LastTrackingDateTime",
                    params={"cnote": awb},
                    headers={"KeyValue": key},
                    timeout=TIMEOUT,
                ).json()
                if rl and isinstance(rl, list) and rl[0].get("LastTrackingHistoryDate"):
                    ev.append(
                        Event(
                            time=f"{rl[0]['LastTrackingHistoryDate']} {rl[0].get('LastTrackingHistoryTime', '')}".strip(),
                            status="Last tracked by SkyKing",
                        )
                    )
            except Exception:
                pass
            return Shipment(
                awb=awb,
                courier="skyking",
                found=True,
                status=f"Issued to {m.group(1).strip()} branch (scan endpoint empty)",
                booked_at=m.group(2),
                origin=m.group(1).strip(),
                official_url=f"https://skyking.co/track?cno={awb}",
                events=ev,
                raw={"issued": issued},
            )
        return _not_found("skyking", awb, raw=data)
    events = [
        Event(
            time=(x.get("DateTime") or ""),
            location=(x.get("Location") or ""),
            status=(x.get("Status") or ""),
            detail=(x.get("RefNo") or ""),
        )
        for x in data
    ]
    status = events[0].status if events else ""
    return Shipment(
        awb=awb,
        courier="skyking",
        found=True,
        status=status,
        official_url=f"https://skyking.co/track?cno={awb}",
        events=events,
        raw=data,
    )


PROVIDERS = {
    "merchants": track_merchants,
    "anjani": track_anjani,
    "shree_maruti": track_maruti,
    "skyking": track_skyking,
}
