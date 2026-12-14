"""Offline tests: batch parser (your exact WhatsApp message), AWB detection,
status categorisation, and provider parsers against captured-live-shaped
fixtures (monkeypatched sessions -- no network)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from courier_tracker.core import parse_batch_text, detect_couriers, Shipment
from courier_tracker import providers

SAMPLE = """[14:25, 10/12/2026] Smit Shah: Bluedart- 9074998
Ganga fashion
[14:25, 10/12/2026] Smit Shah: Dtdt- 124418355
Ruchika mallika
[14:25, 10/12/2026] Smit Shah: Bluedart- 90749918803
Dtdc - 3010994372 Shipping partner: Shree Maruti
AWB: 26035200382777
https://shreemaruti.com/track-shipment/ http://www.merchantscourier.in/tracking.html
https://www.shreetirupaticourier.net/
https://shreeanjani.co.in/tracking/
https://www.dtdc.com/track-your-shipment/
https://www.bluedart.com/tracking
http://skyking.co/track 222901421 -> Merchant courier"""


def test_parse_sample_message():
    got = [(e.awb, e.courier_hint, e.label) for e in parse_batch_text(SAMPLE)]
    assert got == [
        ("9074998", "bluedart", "Ganga fashion"),
        ("124418355", "dtdc", "Ruchika mallika"),
        ("90749918803", "bluedart", ""),
        ("3010994372", "dtdc", ""),
        ("26035200382777", "shree_maruti", ""),
        ("222901421", "merchants", ""),
    ], got


def test_detect():
    assert detect_couriers("26035200382777")[0] == "shree_maruti"
    assert detect_couriers("90749918803")[0] == "bluedart"
    assert detect_couriers("123456789012")[0] == "tirupati"
    assert "merchants" in detect_couriers("222901421")


def test_categorise():
    assert (
        Shipment(awb="1", courier="dtdc", status="Delivered").status_category
        == "delivered"
    )
    assert (
        Shipment(awb="1", courier="dtdc", status="Out for delivery").status_category
        == "out_for_delivery"
    )
    assert (
        Shipment(awb="1", courier="dtdc", status="Shipment picked up").status_category
        == "booked"
    )


class FakeResp:
    def __init__(self, payload):
        self._p = payload
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self._p


class FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.headers = {}

    def post(self, *a, **k):
        return FakeResp(self.payload)

    def get(self, *a, **k):
        return FakeResp(self.payload)


def _patch(payload):
    providers._session = lambda: FakeSession(payload)
    return payload


def test_merchants_fixture():
    _patch(
        {
            "Response": {
                "ErrorDisc": "Success",
                "Tracking": [
                    {
                        "AWBNo": "222901421",
                        "Origin": "BOMBAY",
                        "Destination": "AHMEDABAD",
                        "Status": "DELIVERED",
                        "BookingDate1": "28th November 2026",
                        "DeliveryDate1": "30th November 2026",
                        "Consignee": "JADE",
                        "Shipper_Name": "SERENE",
                    }
                ],
                "Events": [
                    {
                        "EventDate1": "30th November 2026",
                        "EventTime1": "1:48 PM",
                        "Location": "AHMEDABAD",
                        "Status": "SHIPMENT OUT FOR DELIVERY",
                    }
                ],
                "AdditionalData": [{}],
            }
        }
    )
    s = providers.track_merchants("222901421")
    assert (
        s.found
        and s.status_category == "delivered"
        and s.origin == "BOMBAY"
        and len(s.events) == 1
    )


def test_merchants_not_found():
    _patch({"Response": {"ErrorDisc": "AWB does not exist..! ", "Tracking": None}})
    s = providers.track_merchants("999999999")
    assert not s.found and s.status_category == "not_found"


def test_maruti_fixture():
    _patch(
        {
            "orderInformation": {
                "sourceLocation": {
                    "city": "NEW DELHI",
                    "state": "DELHI",
                    "pincode": "110030",
                },
                "destinationLocation": {
                    "city": "DASKROI",
                    "state": "GUJARAT",
                    "pincode": "380059",
                },
                "senderDetails": {"sender_name": "VARDHMAN"},
                "pod_links": ["https://x/pod.jpg"],
            },
            "statuses": [
                {
                    "subcategory": "Order has been delivered",
                    "location": "AHMEDABAD-THALTEJ",
                    "createdAt": "2026-12-10T11:56:21Z",
                }
            ],
        }
    )
    s = providers.track_maruti("26035200382777")
    assert (
        s.found and s.status_category == "delivered" and s.pod_url.endswith("pod.jpg")
    )


def test_anjani_empty_is_not_found():
    _patch(
        {
            "success": True,
            "data": {
                "booking": {"barcode_number": "3010994372", "status_name": ""},
                "booking_tracking": [],
                "drs_list": [],
            },
        }
    )
    s = providers.track_anjani("3010994372")
    assert not s.found and s.status_category == "not_found"


def test_tirupati_detail_parse():
    from courier_tracker.captcha_providers import _tirupati_parse_detail

    html = """<table>
      <tr><td>Doc No.:</td><td>316900031848</td></tr>
      <tr><td>From Center:</td><td>GURGAON-SECTOR-69</td></tr>
      <tr><td>To Center :</td><td>LUDHIANA -HUB</td></tr>
      <tr><td>Date/Time :</td><td>28-04-26 - 08:03 PM</td></tr>
      <tr><td>Consignee :</td><td>VIDIT4</td></tr>
      <tr><td>STATUS</td><td>Delivered On Dated 28-04-26 By LUDHIANA -HUB For Any Query, Contact To -- 123</td></tr>
    </table>"""
    s = _tirupati_parse_detail(html, "316900031848", "https://example.test/detail")
    assert (
        s.found
        and s.status == "Delivered"
        and s.origin == "GURGAON-SECTOR-69"
        and s.consignee == "VIDIT4"
    )
    bad = _tirupati_parse_detail(
        html.replace("GURGAON-SECTOR-69", ""), "316900031848", "https://example.test/d"
    )
    assert not bad.found and bad.status_category == "not_found"


if __name__ == "__main__":
    for name, fn in sorted(
        {k: v for k, v in globals().items() if k.startswith("test_")}.items()
    ):
        fn()
        print("PASS", name)
