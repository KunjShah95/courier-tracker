"""Normalised model, status categorisation, AWB detection, WhatsApp-batch
parsing and the SQLite store/cache."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

COURIERS = {
    "bluedart": {
        "label": "Blue Dart",
        "url": "https://www.bluedart.com/tracking",
        "lengths": (11,),
        "note": "11-digit AWB; captcha-protected",
    },
    "dtdc": {
        "label": "DTDC",
        "url": "https://www.dtdc.com/track-your-shipment/",
        "lengths": (9, 10),
        "note": "9/10-digit CN; captcha-protected",
    },
    "shree_maruti": {
        "label": "Shree Maruti",
        "url": "https://shreemaruti.com/track-shipment/",
        "lengths": (14,),
        "note": "14-digit AWB (HubOps/InnoFulfill)",
    },
    "merchants": {
        "label": "Merchants Courier",
        "url": "http://www.merchantscourier.in/tracking.html",
        "lengths": (9, 10, 11),
        "note": "9-digit AWB (e.g. ex-SkyKing numbers retracked here)",
    },
    "anjani": {
        "label": "Shree Anjani",
        "url": "https://shreeanjani.co.in/tracking/",
        "lengths": (10, 11, 12, 13, 14, 15),
        "note": "10-15 digit docket",
    },
    "tirupati": {
        "label": "Shree Tirupati",
        "url": "https://www.shreetirupaticourier.net/",
        "lengths": (12,),
        "note": "12-digit AWB",
    },
    "skyking": {
        "label": "SkyKing",
        "url": "http://skyking.co/track",
        "lengths": (8, 9, 10, 11, 12),
        "note": "Consignment no.",
    },
}

_ALIASES = {
    "blue dart": "bluedart",
    "bluedart": "bluedart",
    "bd": "bluedart",
    "dtdt": "dtdc",
    "dtdc": "dtdc",
    "shree maruti": "shree_maruti",
    "maruti": "shree_maruti",
    "smile": "shree_maruti",
    "merchant": "merchants",
    "merchants": "merchants",
    "merchants courier": "merchants",
    "merchant courier": "merchants",
    "anjani": "anjani",
    "shree anjani": "anjani",
    "sacs": "anjani",
    "tirupati": "tirupati",
    "shree tirupati": "tirupati",
    "sky king": "skyking",
    "skyking": "skyking",
    "sky": "skyking",
}


def courier_key(name: str | None) -> str | None:
    if not name:
        return None
    k = re.sub(r"\s+", " ", name.strip().lower().replace("_", " ").replace("-", " "))
    if k in _ALIASES:
        return _ALIASES[k]
    for alias, key in _ALIASES.items():
        if alias in k:
            return key
    return None


def clean_awb(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()


def _cat(text: str) -> str:
    t = (text or "").lower()
    if (
        any(w in t for w in ("deliver", "pod"))
        and "out for" not in t
        and "undeliver" not in t
        and "not delivered" not in t
    ):
        return "delivered"
    if "out for delivery" in t or "out_for_delivery" in t or "ofd" == t.strip():
        return "out_for_delivery"
    if any(
        w in t
        for w in (
            "exception",
            "hold",
            "undelivered",
            "not delivered",
            "returned to",
            "return to origin",
            "rto",
            "damaged",
            "lost",
        )
    ):
        return "exception"
    if any(
        w in t
        for w in (
            "booked",
            "picked",
            "received",
            "consignment booked",
            "order confirmed",
            "ready_for_dispatch",
            "ready for dispatch",
        )
    ):
        return "booked"
    if any(
        w in t
        for w in (
            "transit",
            "in transit",
            "arrived",
            "departed",
            "inscan",
            "outscan",
            "dispatched",
            "forward",
            "hub",
        )
    ):
        return "in_transit"
    return "in_transit" if t else "unknown"


@dataclass
class Event:
    time: str = ""
    location: str = ""
    status: str = ""
    detail: str = ""


@dataclass
class Shipment:
    awb: str
    courier: str
    courier_label: str = ""
    found: bool = False
    status: str = ""
    status_category: str = "unknown"  # delivered|out_for_delivery|in_transit|booked|exception|not_found|captcha_required|error|unknown
    origin: str = ""
    destination: str = ""
    booked_at: str = ""
    delivered_at: str = ""
    expected_at: str = ""
    consignee: str = ""
    shipper: str = ""
    pod_url: str = ""
    official_url: str = ""
    events: list = field(default_factory=list)
    error: str = ""
    fetched_at: str = ""
    raw: dict | None = None

    def __post_init__(self):
        if not self.courier_label:
            self.courier_label = COURIERS.get(self.courier, {}).get(
                "label", self.courier
            )
        if not self.official_url:
            self.official_url = COURIERS.get(self.courier, {}).get("url", "")
        if self.status and self.status_category == "unknown":
            self.status_category = _cat(self.status)
        if not self.fetched_at:
            self.fetched_at = datetime.now(timezone.utc).isoformat()
        self.events = [e if isinstance(e, dict) else asdict(e) for e in self.events]

    def to_dict(self, include_raw=False):
        d = asdict(self)
        if not include_raw:
            d.pop("raw", None)
        return d


def detect_couriers(awb: str) -> list[str]:
    """Best-guess couriers for an AWB (length based). Order = likelihood."""
    a = clean_awb(awb)
    if not a.isdigit():
        return list(COURIERS)
    n = len(a)
    out = []
    if n == 14:
        out.append("shree_maruti")
    if n == 11 and a.startswith("9"):
        out.append("bluedart")
    if n == 12:
        out.append("tirupati")
    if n == 10:
        out += ["dtdc", "anjani", "merchants", "skyking"]
    if n == 9:
        out += ["merchants", "dtdc", "skyking"]
    if n == 11:
        out.append("merchants")
    if 10 <= n <= 15:
        out.append("anjani")
    # dedupe, keep order; unlocked + likely first already handled by caller
    seen = []
    for c in out:
        if c not in seen:
            seen.append(c)
    return seen or list(COURIERS)


# ---------------------------------------------------------------- parsing


@dataclass
class ParsedEntry:
    awb: str
    courier_hint: str | None = None
    label: str = ""  # free-text name that followed, e.g. "Ganga fashion"
    raw_line: str = ""


_COURIER_RE = re.compile(
    r"(blue\s*dart|dtdc|dtdt|shree\s*maruti|maruti|merchants?\s*(courier)?|shree\s*anjani|anjani|tirupati|sky\s*king|skyking)",
    re.I,
)
_AWB_RE = re.compile(r"\b[A-Za-z0-9]{6,20}\b")


def parse_batch_text(text: str) -> list[ParsedEntry]:
    """Parse WhatsApp/chat dumps such as::

        [14:25, 10/12/2026] Smit Shah: Bluedart- 90749918803
        DTDC - 3010994372 Shipping partner: Shree Maruti
        AWB: 26035200382777
        http://skyking.co/track 222901421 -> Merchant courier

    Courier names, AWB numbers and trailing names are extracted per line;
    a courier named on one line (or in a URL) applies to following AWBs
    until another courier is named.
    """
    entries: list[ParsedEntry] = []
    current_courier: str | None = None
    pending_courier: str | None = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # strip chat prefix "[14:25, 10/12/2026] Smit Shah: "
        line = re.sub(r"^\[[^\]]*\]\s*[^:]{0,60}:\s*", "", line)
        if pending_courier:
            current_courier = pending_courier
            pending_courier = None
        sp = re.search(r"shipping partner\s*:\s*(.+)$", line, re.I)
        shipping_partner = courier_key(sp.group(1)) if sp else None
        m = _COURIER_RE.search(line)
        line_courier = courier_key(m.group(1)) if m else None
        if line_courier and not (sp and line_courier == shipping_partner):
            current_courier = line_courier
        # arrow form: "222901421 -> Merchant courier"
        arrow = re.search(r"->\s*(.+)$", line)
        arrow_courier = courier_key(arrow.group(1)) if arrow else None
        # candidate tokens that look like AWBs (mostly digits, 6-20 chars)
        found_here = False
        for tok in _AWB_RE.findall(line):
            t = clean_awb(tok)
            if not t.isdigit() or len(t) < 6:
                continue
            if len(t) in (4,) or re.fullmatch(r"(?:19|20)\d{6}", t):  # dates
                continue
            hint = arrow_courier or line_courier or current_courier
            tail = line[line.lower().find(tok.lower()) + len(tok) :].strip(" -\t:")
            label = ""
            if (
                tail
                and not _COURIER_RE.search(tail)
                and "http" not in tail.lower()
                and len(tail) <= 60
                and not re.search(r"(shipping partner|awb)\s*:?", tail, re.I)
            ):
                label = tail
            entries.append(
                ParsedEntry(
                    awb=t, courier_hint=hint, label=label, raw_line=raw_line.strip()
                )
            )
            found_here = True
        if found_here and arrow_courier:
            current_courier = arrow_courier
        if (
            not found_here
            and re.fullmatch(r"[A-Za-z][A-Za-z .&]{2,59}", line)
            and entries
            and not entries[-1].label
        ):
            entries[
                -1
            ].label = line  # e.g. "Ganga fashion" / "Ruchika mallika" under its AWB
        if shipping_partner:
            pending_courier = shipping_partner
    # dedupe same awb+courier, keep first label
    seen, out = set(), []
    for e in entries:
        k = (e.awb, e.courier_hint)
        if k not in seen:
            seen.add(k)
            out.append(e)
    return out


# ---------------------------------------------------------------- store


class Store:
    def __init__(self, path: str | Path = "courier_tracker.db"):
        self.path = str(path)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS shipments(
                awb TEXT, courier TEXT, label TEXT DEFAULT '', payload TEXT,
                fetched_at REAL, PRIMARY KEY(awb, courier))""")
            c.execute("""CREATE TABLE IF NOT EXISTS history(
                id INTEGER PRIMARY KEY AUTOINCREMENT, awb TEXT, courier TEXT,
                status TEXT, category TEXT, at REAL)""")

    def _conn(self):
        return sqlite3.connect(self.path, timeout=30)

    def get(self, awb, courier, max_age_s=1800):
        with self._lock, self._conn() as c:
            r = c.execute(
                "SELECT payload, fetched_at FROM shipments WHERE awb=? AND courier=?",
                (awb, courier),
            ).fetchone()
        if r and (time.time() - r[1]) < max_age_s:
            try:
                return json.loads(r[0])
            except Exception:
                return None
        return None

    def put(self, ship: Shipment, label=""):
        return self.put_entry(ship, label)

    def put_entry(self, ship: Shipment, label=""):
        payload = json.dumps(ship.to_dict())
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO shipments(awb,courier,label,payload,fetched_at) VALUES(?,?,?,?,?)",
                (ship.awb, ship.courier, label, payload, time.time()),
            )
            c.execute(
                "INSERT INTO history(awb,courier,status,category,at) VALUES(?,?,?,?,?)",
                (
                    ship.awb,
                    ship.courier,
                    ship.status,
                    ship.status_category,
                    time.time(),
                ),
            )

    def delete(self, awb, courier=None):
        with self._lock, self._conn() as c:
            if courier:
                cur = c.execute(
                    "DELETE FROM shipments WHERE awb=? AND courier=?", (awb, courier)
                )
            else:
                cur = c.execute("DELETE FROM shipments WHERE awb=?", (awb,))
            return cur.rowcount or 0

    def list_shipments(self, limit=200):
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT payload,label FROM shipments ORDER BY fetched_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for payload, label in rows:
            try:
                d = json.loads(payload)
                d["label"] = label or ""
                out.append(d)
            except Exception:
                pass
        return out
