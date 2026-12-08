"""Automated tests for JNCT Bus Live GPS, Drivers, Stoppages, and Gemini AI."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import db  # noqa: E402
import gemini_service  # noqa: E402
import server  # noqa: E402


class _FakeSocket:
    """In-memory socket shim for exercising BaseHTTPRequestHandler without TCP ports."""

    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):  # noqa: ANN002, ANN003
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


class JNCTBusTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_bus.db")
        os.environ["QUIET_SERVER_LOGS"] = "1"
        db.init_db(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _request(self, method: str, path: str, payload: dict | None = None) -> tuple[int, bytes, dict]:
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else b""
        headers = [f"{method} {path} HTTP/1.1", "Host: localhost"]
        if payload is not None:
            headers.append("Content-Type: application/json")
            headers.append(f"Content-Length: {len(body_bytes)}")
        raw_req = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + body_bytes

        sock = _FakeSocket(raw_req)

        class BoundHandler(server.CampusRequestHandler):
            db_path = self.db_path

        BoundHandler(sock, ("127.0.0.1", 0), None)
        raw_resp = sock._wfile.getvalue()
        head_raw, _, resp_body = raw_resp.partition(b"\r\n\r\n")
        status_line = head_raw.decode("utf-8").splitlines()[0]
        status_code = int(status_line.split(" ")[1])
        return status_code, resp_body, json.loads(resp_body.decode("utf-8")) if resp_body.startswith(b"{") else {}

    def test_health_overview_nearby_and_static_ui(self) -> None:
        status, _, health = self._request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        status, _, overview = self._request("GET", "/api/campus/overview?student_lat=23.2335&student_lng=77.4345")
        self.assertEqual(status, 200)
        self.assertEqual(overview["summary"]["total_buses"], 10)
        self.assertGreaterEqual(overview["summary"]["total_drivers"], 13)
        self.assertEqual(overview["summary"]["nearest_stoppage"]["stop_name"], "MP Nagar Zone 2")
        self.assertTrue(overview["reference_point"]["is_user_gps"])

        status_html, html_bytes, _ = self._request("GET", "/")
        self.assertEqual(status_html, 200)
        self.assertIn(b"JNCT Transit", html_bytes)
        self.assertNotIn(b"Canteen", html_bytes)

        status_trav, _, err_trav = self._request("GET", "/../server.py")
        self.assertEqual(status_trav, 403)
        self.assertIn("Forbidden", err_trav["error"])

    def test_bus_driver_gps_and_stoppage_customization(self) -> None:
        status, _, res = self._request(
            "POST",
            "/api/bus/customize",
            {
                "route_code": "JNCT-11",
                "route_name": "New Market ↔ JNCT",
                "driver_name": "Karan Thakur",
                "driver_phone": "+91-98260-99999",
                "speed_kmh": 30,
                "seats_available": 25,
                "capacity": 40,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(res["bus"]["driver_name"], "Karan Thakur")
        self.assertEqual(len(res["bus"]["stoppages"]), 2)

        # Add extra shift driver and switch active driver
        status_dr, _, dr_res = self._request(
            "POST",
            "/api/driver/add",
            {
                "route_code": "JNCT-11",
                "driver_name": "Mohit Verma",
                "driver_phone": "+91-98260-88888",
                "shift_label": "Evening Shift",
                "make_active": False,
            },
        )
        self.assertEqual(status_dr, 200)
        drv_id = dr_res["driver"]["id"]
        status_act, _, act_res = self._request("POST", "/api/driver/activate", {"id": drv_id})
        self.assertEqual(status_act, 200)
        self.assertEqual(act_res["driver"]["driver_name"], "Mohit Verma")
        status_del_dr, _, _ = self._request("POST", "/api/driver/delete", {"id": drv_id})
        self.assertEqual(status_del_dr, 200)

        status_st, _, st_res = self._request(
            "POST",
            "/api/stoppage/save",
            {
                "route_code": "JNCT-11",
                "stop_name": "Indrapuri Sector C",
                "stop_order": 1,
                "lat": 23.2500,
                "lng": 77.4600,
                "landmark": "BHEL Gate",
            },
        )
        self.assertEqual(status_st, 200)
        stop_id = st_res["stoppage"]["id"]

        status_gps, _, gps_res = self._request(
            "POST",
            "/api/bus/gps",
            {
                "route_code": "JNCT-11",
                "lat": 23.2505,
                "lng": 77.4605,
                "speed_kmh": 35,
                "heading_deg": 120.5,
                "gps_accuracy_m": 9.0,
                "gps_source": "phone_gps",
                "student_lat": 23.2510,
                "student_lng": 77.4610,
            },
        )
        self.assertEqual(status_gps, 200)
        self.assertEqual(gps_res["bus"]["gps_source"], "phone_gps")
        self.assertEqual(gps_res["bus"]["heading_deg"], 120.5)
        self.assertEqual(gps_res["bus"]["gps_accuracy_m"], 9.0)
        self.assertEqual(gps_res["bus"]["next_stoppage"], "Indrapuri Sector C")
        self.assertEqual(gps_res["bus"]["next_eta_mins"], 1)

        status_del_st, _, _ = self._request("POST", "/api/stoppage/delete", {"id": stop_id})
        self.assertEqual(status_del_st, 200)
        status_del_bus, _, _ = self._request("POST", "/api/bus/delete", {"route_code": "JNCT-11"})
        self.assertEqual(status_del_bus, 200)

        # Add and delete nearby store
        status_pl, _, pl_res = self._request(
            "POST",
            "/api/place/save",
            {"name": "Campus Book Depot", "category": "store", "lat": 23.2840, "lng": 77.4700, "notes": "Notebooks"},
        )
        self.assertEqual(status_pl, 200)
        self.assertEqual(pl_res["place"]["name"], "Campus Book Depot")
        status_del_pl, _, _ = self._request("POST", "/api/place/delete", {"id": pl_res["place"]["id"]})
        self.assertEqual(status_del_pl, 200)

    def test_assistant_driver_and_nearby_hinglish_query(self) -> None:
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            status, _, reply = self._request(
                "POST",
                "/api/assistant",
                {
                    "message": "Mere aas paas kaunsi bus aur store hai, bus timing aur kab pahucha degi?",
                    "student_lat": 23.2355,
                    "student_lng": 77.4352,
                },
            )
        self.assertEqual(status, 200)
        self.assertIn("Live Bus Timing & Arrival:", reply["reply"])
        self.assertIn("Nearest Stoppage:", reply["reply"])
        self.assertIn("Aas-Paas Stores & Landmarks:", reply["reply"])
        self.assertIn("Rajesh Verma", reply["reply"])

    def test_assistant_gemini_function_calling_loop(self) -> None:
        mock_responses = [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "functionCall": {
                                        "name": "query_campus_buses",
                                        "args": {"route_filter": "JNCT-01"},
                                    }
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": "JNCT-01 ke driver Rajesh Verma (+91-98260-11201) hain aur next stoppage Chetak Bridge par 1 min me pahuchegi."
                                }
                            ]
                        }
                    }
                ]
            },
        ]

        with patch.object(gemini_service, "_call_gemini_http", side_effect=mock_responses):
            status, _, reply = self._request(
                "POST",
                "/api/assistant",
                {"message": "JNCT-01 me driver kaun hai aur stoppage ETA batao", "api_key": "fake-test-key"},
            )

        self.assertEqual(status, 200)
        self.assertEqual(reply["mode"], "gemini_live")
        self.assertIn("Rajesh Verma", reply["reply"])
        self.assertEqual(reply["tool_trace"][0]["tool"], "query_campus_buses")
        self.assertTrue(any(a["type"] == "focus_bus" for a in reply["suggested_actions"]))

    def test_cumulative_eta_crowd_lock_and_reset(self) -> None:
        # 1. Cumulative road-chain ETA on JNCT-01 (later stop >= earlier stop after nearest)
        _, _, ov = self._request("GET", "/api/campus/overview")
        jnct1 = next(b for b in ov["campus_buses"] if b["route_code"] == "JNCT-01")
        stops = jnct1["stoppages"]
        self.assertGreaterEqual(stops[-1]["eta_mins"], stops[2]["eta_mins"])

        # 2. Crowd status update
        status_cr, _, cr_res = self._request(
            "POST",
            "/api/bus/crowd",
            {"route_code": "JNCT-01", "crowd_status": "Bus Full"},
        )
        self.assertEqual(status_cr, 200)
        self.assertEqual(cr_res["bus"]["crowd_status"], "Bus Full")
        self.assertEqual(cr_res["bus"]["seats_available"], 0)

        # 3. Presenter Lock blocks deletes without PIN, allows with PIN
        status_lk, _, lk_res = self._request(
            "POST",
            "/api/admin/lock",
            {"locked": True, "admin_pin": "1234"},
        )
        self.assertEqual(status_lk, 200)
        self.assertTrue(lk_res["admin_locked"])

        status_blk, _, blk_res = self._request("POST", "/api/bus/delete", {"route_code": "JNCT-01"})
        self.assertEqual(status_blk, 403)
        self.assertIn("PIN", blk_res["error"])

        # Unlock and reset demo cleanly
        status_unlk, _, _ = self._request("POST", "/api/admin/lock", {"locked": False, "admin_pin": "1234"})
        self.assertEqual(status_unlk, 200)
        status_rst, _, rst_res = self._request("POST", "/api/demo/reset", {})
        self.assertEqual(status_rst, 200)
        jnct1_after = next(b for b in rst_res["overview"]["campus_buses"] if b["route_code"] == "JNCT-01")
        self.assertEqual(jnct1_after["crowd_status"], "Seats Available")

    def test_direction_incidents_alternates_and_boarding_passes(self) -> None:
        # 1. Trip direction toggle (to_city reverses stoppages order)
        _, _, ov_morning = self._request("GET", "/api/campus/overview")
        morning_first_stop = next(b for b in ov_morning["campus_buses"] if b["route_code"] == "JNCT-01")["stoppages"][0]["stop_name"]

        st_dir, _, dir_res = self._request("POST", "/api/direction", {"direction": "to_city"})
        self.assertEqual(st_dir, 200)
        self.assertEqual(dir_res["trip_direction"], "to_city")
        evening_first_stop = next(b for b in dir_res["overview"]["campus_buses"] if b["route_code"] == "JNCT-01")["stoppages"][0]["stop_name"]
        self.assertNotEqual(morning_first_stop, evening_first_stop)

        self._request("POST", "/api/direction", {"direction": "to_campus"})

        # 2. Create & cancel boarding pass
        before_bus = next(b for b in ov_morning["campus_buses"] if b["route_code"] == "JNCT-01")
        before_seats = before_bus["seats_available"]

        st_bp, _, bp_res = self._request(
            "POST",
            "/api/boarding/create",
            {"route_code": "JNCT-01", "stop_name": "MP Nagar Zone 2", "student_name": "Piyush"},
        )
        self.assertEqual(st_bp, 200)
        pass_code = bp_res["boarding_pass"]["pass_code"]
        self.assertTrue(pass_code.startswith("BP-"))
        self.assertEqual(bp_res["boarding_pass"]["seats_available"], before_seats - 1)

        # Cancel pass restores seat
        st_cn, _, cn_res = self._request("POST", "/api/boarding/cancel", {"pass_code": pass_code})
        self.assertEqual(st_cn, 200)
        after_bus = next(b for b in cn_res["overview"]["campus_buses"] if b["route_code"] == "JNCT-01")
        self.assertEqual(after_bus["seats_available"], before_seats)

        # 3. Incident breakdown blocks boarding & populates alternates + AI advice
        st_inc, _, inc_res = self._request(
            "POST",
            "/api/bus/incident",
            {"route_code": "JNCT-01", "incident_status": "Breakdown", "delay_mins": 25, "incident_note": "Tyre puncture"},
        )
        self.assertEqual(st_inc, 200)
        self.assertEqual(inc_res["bus"]["incident_status"], "Breakdown")

        st_alt, _, alt_res = self._request("GET", "/api/bus/alternates?route_code=JNCT-01")
        self.assertEqual(st_alt, 200)
        self.assertGreater(len(alt_res["alternates"]), 0)
        self.assertTrue(all(a["route_code"] != "JNCT-01" for a in alt_res["alternates"]))

        # Breakdown rejects new boarding pass cleanly with 400
        st_fail, _, fail_res = self._request(
            "POST",
            "/api/boarding/create",
            {"route_code": "JNCT-01", "stop_name": "MP Nagar Zone 2"},
        )
        self.assertEqual(st_fail, 400)
        self.assertIn("breakdown", fail_res["error"].lower())

        # AI fallback responds cleanly to delay / alternate / booking query
        st_ai, _, ai_res = self._request(
            "POST",
            "/api/assistant",
            {"message": "JNCT-01 breakdown hai, alternate bus batao"},
        )
        self.assertEqual(st_ai, 200)
        self.assertTrue(any(t["tool"] == "suggest_alternate_bus" for t in ai_res["tool_trace"]))


if __name__ == "__main__":
    unittest.main()
