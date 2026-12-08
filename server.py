"""Threaded HTTP API & static file server for CampusPulse AI."""

from __future__ import annotations

import json
import mimetypes
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import db
import gemini_service

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


class _Broadcaster:
    """Thread-safe SSE event broadcaster using a Condition variable."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self.version = 1

    def notify(self) -> int:
        with self._cond:
            self.version += 1
            self._cond.notify_all()
            return self.version

    def wait_next(self, last_version: int, timeout: float = 20.0) -> tuple[int, bool]:
        with self._cond:
            if self.version != last_version:
                return self.version, True
            changed = self._cond.wait(timeout=timeout)
            return self.version, changed and (self.version != last_version)


def _parse_opt_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    return float(val)


class CampusRequestHandler(BaseHTTPRequestHandler):
    """REST API and static UI request handler."""

    db_path: str | None = None
    broadcaster: _Broadcaster = _Broadcaster()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if os.environ.get("QUIET_SERVER_LOGS") == "1":
            return
        super().log_message(format, *args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 1_000_000:
            raise ValueError("Payload too large.")
        raw = self.rfile.read(length).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _serve_static(self, rel_path: str) -> None:
        clean = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
        static_root = os.path.realpath(STATIC_DIR)
        target = os.path.realpath(os.path.join(static_root, clean))
        if not target.startswith(static_root + os.sep) and target != os.path.join(static_root, "index.html"):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path."})
            return
        if not os.path.isfile(target):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found."})
            return

        mime_type, _ = mimetypes.guess_type(target)
        with open(target, "rb") as fh:
            content = fh.read()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime_type or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            gemini_service.load_dotenv_file()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "gemini_configured": bool(os.environ.get("GEMINI_API_KEY")),
                    "model": os.environ.get("GEMINI_MODEL", gemini_service.DEFAULT_GEMINI_MODEL),
                },
            )
            return

        if path == "/api/campus/overview":
            qs = parse_qs(parsed.query)
            s_lat = _parse_opt_float(qs.get("student_lat", [None])[0])
            s_lng = _parse_opt_float(qs.get("student_lng", [None])[0])
            overview = db.get_campus_overview(db_path=self.db_path, student_lat=s_lat, student_lng=s_lng)
            self._send_json(HTTPStatus.OK, overview)
            return

        if path == "/api/bus/alternates":
            qs = parse_qs(parsed.query)
            route_code = str(qs.get("route_code", [""])[0] or "")
            s_lat = _parse_opt_float(qs.get("student_lat", [None])[0])
            s_lng = _parse_opt_float(qs.get("student_lng", [None])[0])
            alternates = db.suggest_alternate_buses(
                broken_route_code=route_code,
                student_lat=s_lat,
                student_lng=s_lng,
                db_path=self.db_path,
            )
            self._send_json(HTTPStatus.OK, {"route_code": route_code, "alternates": alternates})
            return

        if path == "/api/stream":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            last_ver = self.broadcaster.version
            try:
                self.wfile.write(f"retry: 3000\nevent: update\ndata: {json.dumps({'version': last_ver})}\n\n".encode("utf-8"))
                self.wfile.flush()
                while True:
                    new_ver, changed = self.broadcaster.wait_next(last_ver, timeout=20.0)
                    if changed:
                        last_ver = new_ver
                        msg = f"event: update\ndata: {json.dumps({'version': new_ver})}\n\n"
                    else:
                        msg = ": keepalive\n\n"
                    self.wfile.write(msg.encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        if path.startswith("/api/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
            return

        self._serve_static(path)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        try:
            expected_pin = os.environ.get("ADMIN_PIN", "1234")
            provided_pin = str(body.get("admin_pin") or self.headers.get("X-Admin-Pin") or "").strip()
            protected_paths = {
                "/api/scenario",
                "/api/demo/reset",
                "/api/bus/customize",
                "/api/bus/delete",
                "/api/driver/add",
                "/api/driver/activate",
                "/api/driver/delete",
                "/api/stoppage/save",
                "/api/stoppage/delete",
                "/api/place/save",
                "/api/place/delete",
            }
            if path in protected_paths and db.is_admin_locked(self.db_path) and provided_pin != expected_pin:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Presenter Lock active. Enter Admin PIN (default 1234) to edit or delete."},
                )
                return

            if path == "/api/admin/lock":
                if provided_pin != expected_pin:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Admin PIN."})
                    return
                locked = db.set_admin_lock(bool(body.get("locked", False)), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"admin_locked": locked, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/demo/reset":
                result = db.switch_scenario("normal", db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(HTTPStatus.OK, {"result": result, "overview": db.get_campus_overview(self.db_path)})
                return

            if path == "/api/direction":
                direction = db.set_trip_direction(str(body.get("direction", "to_campus")), db_path=self.db_path)
                self.broadcaster.notify()
                s_lat = _parse_opt_float(body.get("student_lat"))
                s_lng = _parse_opt_float(body.get("student_lng"))
                self._send_json(
                    HTTPStatus.OK,
                    {"trip_direction": direction, "overview": db.get_campus_overview(self.db_path, s_lat, s_lng)},
                )
                return

            if path == "/api/bus/incident":
                s_lat = _parse_opt_float(body.get("student_lat"))
                s_lng = _parse_opt_float(body.get("student_lng"))
                bus = db.update_bus_incident(
                    route_code=str(body.get("route_code", "")),
                    incident_status=str(body.get("incident_status", "On Time")),
                    delay_mins=int(body.get("delay_mins") or 0),
                    incident_note=str(body.get("incident_note") or ""),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"bus": bus, "overview": db.get_campus_overview(self.db_path, s_lat, s_lng)},
                )
                return

            if path == "/api/boarding/create":
                s_lat = _parse_opt_float(body.get("student_lat"))
                s_lng = _parse_opt_float(body.get("student_lng"))
                boarding_pass = db.create_boarding_pass(
                    route_code=str(body.get("route_code", "")),
                    stop_name=str(body.get("stop_name", "")),
                    student_name=str(body.get("student_name") or "Student"),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"boarding_pass": boarding_pass, "overview": db.get_campus_overview(self.db_path, s_lat, s_lng)},
                )
                return

            if path == "/api/boarding/cancel":
                s_lat = _parse_opt_float(body.get("student_lat"))
                s_lng = _parse_opt_float(body.get("student_lng"))
                res = db.cancel_boarding_pass(pass_code=str(body.get("pass_code", "")), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {**res, "overview": db.get_campus_overview(self.db_path, s_lat, s_lng)},
                )
                return

            if path == "/api/bus/crowd":
                bus = db.update_bus_crowd(
                    route_code=str(body.get("route_code", "")),
                    crowd_status=str(body.get("crowd_status", "Seats Available")),
                    seats_available=int(body["seats_available"]) if body.get("seats_available") is not None else None,
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"bus": bus, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/driver/add":
                drv = db.add_bus_driver(
                    route_code=str(body.get("route_code", "")),
                    driver_name=str(body.get("driver_name", "")),
                    driver_phone=str(body.get("driver_phone") or "+91-98000-00000"),
                    shift_label=str(body.get("shift_label") or "Shift Driver"),
                    make_active=bool(body.get("make_active", False)),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(HTTPStatus.OK, {"driver": drv, "overview": db.get_campus_overview(self.db_path)})
                return

            if path == "/api/driver/activate":
                drv = db.set_active_driver(driver_id=int(body["id"]), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(HTTPStatus.OK, {"driver": drv, "overview": db.get_campus_overview(self.db_path)})
                return

            if path == "/api/driver/delete":
                res = db.delete_bus_driver(driver_id=int(body["id"]), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(HTTPStatus.OK, {**res, "overview": db.get_campus_overview(self.db_path)})
                return

            if path == "/api/scenario":
                result = db.switch_scenario(
                    scenario=str(body.get("scenario", "normal")),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(HTTPStatus.OK, {"result": result, "overview": db.get_campus_overview(self.db_path)})
                return

            if path == "/api/bus/gps":
                s_lat = _parse_opt_float(body.get("student_lat"))
                s_lng = _parse_opt_float(body.get("student_lng"))
                bus = db.update_bus_gps(
                    route_code=str(body.get("route_code", "")),
                    lat=float(body["lat"]),
                    lng=float(body["lng"]),
                    speed_kmh=_parse_opt_float(body.get("speed_kmh")),
                    gps_source=str(body.get("gps_source") or "phone_gps"),
                    heading_deg=_parse_opt_float(body.get("heading_deg")),
                    gps_accuracy_m=_parse_opt_float(body.get("gps_accuracy_m")),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"bus": bus, "overview": db.get_campus_overview(self.db_path, s_lat, s_lng)},
                )
                return

            if path == "/api/bus/simulate":
                s_lat = _parse_opt_float(body.get("student_lat"))
                s_lng = _parse_opt_float(body.get("student_lng"))
                db.simulate_bus_step(route_code=body.get("route_code"), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"overview": db.get_campus_overview(self.db_path, s_lat, s_lng)},
                )
                return

            if path == "/api/bus/customize":
                bus = db.upsert_bus_driver(
                    route_code=str(body.get("route_code", "")),
                    route_name=str(body.get("route_name", "")),
                    driver_name=str(body.get("driver_name", "")),
                    driver_phone=str(body.get("driver_phone") or "+91-98000-00000"),
                    bay=str(body.get("bay") or "Bay 1 · Main Gate"),
                    capacity=int(body.get("capacity") or 42),
                    seats_available=int(body.get("seats_available") or 20),
                    speed_kmh=float(body.get("speed_kmh") or 28.0),
                    status=str(body.get("status") or "En Route"),
                    route_color=str(body.get("route_color") or "#2563eb"),
                    departure_time=str(body.get("departure_time") or "08:00 AM"),
                    frequency_mins=int(body.get("frequency_mins") or 30),
                    current_lat=_parse_opt_float(body.get("current_lat")),
                    current_lng=_parse_opt_float(body.get("current_lng")),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"bus": bus, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/bus/delete":
                res = db.delete_bus(route_code=str(body.get("route_code", "")), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {**res, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/stoppage/save":
                stop = db.upsert_stoppage(
                    stop_id=int(body["id"]) if body.get("id") is not None else None,
                    route_code=str(body.get("route_code", "")),
                    stop_name=str(body.get("stop_name", "")),
                    lat=float(body["lat"]),
                    lng=float(body["lng"]),
                    stop_order=int(body.get("stop_order") or 1),
                    landmark=str(body.get("landmark") or ""),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"stoppage": stop, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/stoppage/delete":
                res = db.delete_stoppage(stop_id=int(body["id"]), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {**res, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/place/save":
                place = db.upsert_place(
                    place_id=int(body["id"]) if body.get("id") is not None else None,
                    name=str(body.get("name", "")),
                    category=str(body.get("category") or "store"),
                    lat=float(body["lat"]),
                    lng=float(body["lng"]),
                    open_hours=str(body.get("open_hours") or "08:00 AM - 10:00 PM"),
                    notes=str(body.get("notes") or ""),
                    db_path=self.db_path,
                )
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {"place": place, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/place/delete":
                res = db.delete_place(place_id=int(body["id"]), db_path=self.db_path)
                self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {**res, "overview": db.get_campus_overview(self.db_path)},
                )
                return

            if path == "/api/assistant":
                s_lat = _parse_opt_float(body.get("student_lat"))
                s_lng = _parse_opt_float(body.get("student_lng"))
                reply = gemini_service.ask_campus_assistant(
                    message=str(body.get("message", "")),
                    api_key_override=body.get("api_key"),
                    model_override=body.get("model"),
                    history=body.get("history"),
                    student_lat=s_lat,
                    student_lng=s_lng,
                    db_path=self.db_path,
                )
                if any(t.get("tool") == "create_boarding_pass" for t in reply.get("tool_trace", [])):
                    self.broadcaster.notify()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        **reply,
                        "overview": db.get_campus_overview(self.db_path, s_lat, s_lng),
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Server error: {exc}"})


def create_server(host: str = "127.0.0.1", port: int = 8080, db_path: str | None = None) -> ThreadingHTTPServer:
    """Initialize SQLite database and create a configured ThreadingHTTPServer."""
    db.init_db(db_path=db_path)
    server_broadcaster = _Broadcaster()

    class BoundHandler(CampusRequestHandler):
        pass

    class BoundServer(ThreadingHTTPServer):
        daemon_threads = True

    BoundHandler.db_path = db_path
    BoundHandler.broadcaster = server_broadcaster
    return BoundServer((host, port), BoundHandler)


def main() -> None:
    gemini_service.load_dotenv_file()
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    server = create_server(host=host, port=port)
    print(f"CampusPulse AI server running at http://127.0.0.1:{port} (bound to {host}:{port})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down CampusPulse AI server.")
        server.server_close()


if __name__ == "__main__":
    main()
