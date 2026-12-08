"""SQLite persistence, live GPS Haversine ETA, bus schedules, and nearby stores for JNCT Bus Live."""

from __future__ import annotations

import math
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator

DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "campus.db")
JNCT_CAMPUS_LAT = 23.2845
JNCT_CAMPUS_LNG = 77.4710


def get_db_path() -> str:
    """Return the active SQLite database path."""
    return os.environ.get("CAMPUS_DB_PATH", DEFAULT_DB_PATH)


@contextmanager
def get_conn(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection configured with row factory and foreign keys."""
    path = db_path or get_db_path()
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clock_after(minutes: int) -> str:
    return (datetime.now() + timedelta(minutes=max(1, int(minutes)))).strftime("%I:%M %p")


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two GPS coordinates."""
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute compass bearing in degrees from point 1 to point 2."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dl = math.radians(lng2 - lng1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return round((math.degrees(math.atan2(y, x)) + 360.0) % 360.0, 1)


def _ensure_bus_columns(conn: sqlite3.Connection) -> None:
    """Migrate existing campus_buses table if older columns are missing."""
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(campus_buses)").fetchall()}
    migrations = [
        ("driver_name", "TEXT NOT NULL DEFAULT 'Assigned Driver'"),
        ("driver_phone", "TEXT NOT NULL DEFAULT '+91-98000-00000'"),
        ("current_lat", "REAL NOT NULL DEFAULT 23.2599"),
        ("current_lng", "REAL NOT NULL DEFAULT 77.4126"),
        ("speed_kmh", "REAL NOT NULL DEFAULT 28.0"),
        ("gps_source", "TEXT NOT NULL DEFAULT 'simulator'"),
        ("last_gps_at", "TEXT NOT NULL DEFAULT ''"),
        ("route_color", "TEXT NOT NULL DEFAULT '#2563eb'"),
        ("heading_deg", "REAL NOT NULL DEFAULT 45.0"),
        ("gps_accuracy_m", "REAL NOT NULL DEFAULT 15.0"),
        ("departure_time", "TEXT NOT NULL DEFAULT '08:00 AM'"),
        ("frequency_mins", "INTEGER NOT NULL DEFAULT 30"),
        ("crowd_status", "TEXT NOT NULL DEFAULT 'Seats Available'"),
        ("delay_mins", "INTEGER NOT NULL DEFAULT 0"),
        ("incident_status", "TEXT NOT NULL DEFAULT 'On Time'"),
        ("incident_note", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col, ddl in migrations:
        if col not in cols:
            conn.execute(f"ALTER TABLE campus_buses ADD COLUMN {col} {ddl}")


def init_db(db_path: str | None = None) -> None:
    """Create bus/stoppage/store tables if missing and seed default JNCT routes."""
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS campus_buses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                route_code TEXT NOT NULL UNIQUE,
                route_name TEXT NOT NULL,
                bay TEXT NOT NULL,
                next_eta_mins INTEGER NOT NULL,
                seats_available INTEGER NOT NULL,
                capacity INTEGER NOT NULL,
                status TEXT NOT NULL,
                driver_name TEXT NOT NULL DEFAULT 'Assigned Driver',
                driver_phone TEXT NOT NULL DEFAULT '+91-98000-00000',
                current_lat REAL NOT NULL DEFAULT 23.2599,
                current_lng REAL NOT NULL DEFAULT 77.4126,
                speed_kmh REAL NOT NULL DEFAULT 28.0,
                gps_source TEXT NOT NULL DEFAULT 'simulator',
                last_gps_at TEXT NOT NULL DEFAULT '',
                route_color TEXT NOT NULL DEFAULT '#2563eb',
                heading_deg REAL NOT NULL DEFAULT 45.0,
                gps_accuracy_m REAL NOT NULL DEFAULT 15.0,
                departure_time TEXT NOT NULL DEFAULT '08:00 AM',
                frequency_mins INTEGER NOT NULL DEFAULT 30,
                crowd_status TEXT NOT NULL DEFAULT 'Seats Available',
                delay_mins INTEGER NOT NULL DEFAULT 0,
                incident_status TEXT NOT NULL DEFAULT 'On Time',
                incident_note TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS boarding_passes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pass_code TEXT NOT NULL UNIQUE,
                route_code TEXT NOT NULL,
                stop_name TEXT NOT NULL,
                student_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'confirmed',
                created_at TEXT NOT NULL,
                FOREIGN KEY (route_code) REFERENCES campus_buses(route_code) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS bus_stoppages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                route_code TEXT NOT NULL,
                stop_name TEXT NOT NULL,
                stop_order INTEGER NOT NULL,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                landmark TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (route_code) REFERENCES campus_buses(route_code) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS bus_drivers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                route_code TEXT NOT NULL,
                driver_name TEXT NOT NULL,
                driver_phone TEXT NOT NULL DEFAULT '+91-98000-00000',
                shift_label TEXT NOT NULL DEFAULT 'Morning Shift',
                is_active INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (route_code) REFERENCES campus_buses(route_code) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS nearby_places (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'store',
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                open_hours TEXT NOT NULL DEFAULT '08:00 AM - 10:00 PM',
                notes TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS campus_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        _ensure_bus_columns(conn)
        existing_buses = conn.execute("SELECT COUNT(*) AS cnt FROM campus_buses").fetchone()["cnt"]
        existing_stops = conn.execute("SELECT COUNT(*) AS cnt FROM bus_stoppages").fetchone()["cnt"]
        existing_places = conn.execute("SELECT COUNT(*) AS cnt FROM nearby_places").fetchone()["cnt"]
        existing_drivers = conn.execute("SELECT COUNT(*) AS cnt FROM bus_drivers").fetchone()["cnt"]
        if existing_buses == 0 or existing_stops == 0:
            seed_scenario(conn, "normal")
        else:
            if existing_places == 0:
                _seed_places(conn)
            if existing_drivers == 0:
                for b in conn.execute("SELECT route_code, driver_name, driver_phone FROM campus_buses").fetchall():
                    conn.execute(
                        "INSERT INTO bus_drivers (route_code, driver_name, driver_phone, shift_label, is_active) VALUES (?, ?, ?, 'Primary Shift', 1)",
                        (b["route_code"], b["driver_name"], b["driver_phone"]),
                    )


def _seed_places(conn: sqlite3.Connection) -> None:
    places = [
        ("JNCT Campus Mart & Stationery", "store", 23.2842, 77.4705, "08:00 AM - 08:00 PM", "Books, Printout & Snacks"),
        ("Ayodhya Nagar General Store", "store", 23.2688, 77.4535, "07:00 AM - 10:30 PM", "Groceries & Recharge"),
        ("DB City Mall & Stores (MP Nagar)", "store", 23.2330, 77.4302, "10:00 AM - 10:00 PM", "Shopping, Food & ATM"),
        ("Chetak Medicos & Pharmacy", "medical", 23.2472, 77.4375, "24 Hours", "Medical Store & First Aid"),
        ("Piplani Chai & Tiffin Corner", "food", 23.2468, 77.4785, "06:30 AM - 10:00 PM", "Tea, Poha & Quick Snacks"),
        ("Kolar Super Mart", "store", 23.1935, 77.4135, "08:00 AM - 10:00 PM", "Daily Needs & Cold Drinks"),
        ("Anand Nagar Stationery & Cafe", "store", 23.2615, 77.4750, "08:00 AM - 09:30 PM", "Photocopy & Snacks"),
        ("BHEL Petrol Pump & Mini Store", "fuel", 23.2545, 77.4775, "24 Hours", "Fuel, Air & Convenience Shop"),
    ]
    conn.executemany(
        "INSERT INTO nearby_places (name, category, lat, lng, open_hours, notes) VALUES (?, ?, ?, ?, ?, ?)",
        places,
    )


def seed_scenario(conn: sqlite3.Connection, scenario: str = "normal") -> dict[str, Any]:
    """Reset bus fleet telemetry to a deterministic scenario."""
    if scenario not in ("normal", "morning_rush", "evening_return", "lunch_rush", "exam_week"):
        raise ValueError(f"Unsupported scenario: {scenario}")

    now = _now_iso()
    conn.execute("DELETE FROM boarding_passes")
    conn.execute("DELETE FROM bus_drivers")
    conn.execute("DELETE FROM bus_stoppages")
    conn.execute("DELETE FROM campus_buses")
    conn.execute("DELETE FROM nearby_places")

    speed_factor = 0.72 if scenario in ("morning_rush", "lunch_rush") else 1.0
    buses = [
        ("JNCT-01", "JNCT ↔ MP Nagar Express", "Bay 1 · Main Gate", 5, 14, 42, "En Route",
         "Rajesh Verma", "+91-98260-11201", 23.2495, 77.4385, round(32.0 * speed_factor, 1), "simulator", now, "#1a73e8", 35.0, 14.0, "07:30 AM", 20),
        ("JNCT-02", "JNCT ↔ Kolar Road", "Bay 2 · Admin Plaza", 11, 22, 42, "En Route",
         "Suresh Tiwari", "+91-98260-22402", 23.2240, 77.4220, round(28.0 * speed_factor, 1), "simulator", now, "#059669", 30.0, 14.0, "07:45 AM", 25),
        ("JNCT-03", "Hostel Loop ↔ Central Gate", "Bay 3 · Hostel Circle", 3, 8, 30, "Approaching",
         "Mahesh Patel", "+91-98260-33503", 23.2740, 77.4620, round(24.0 * speed_factor, 1), "simulator", now, "#d97706", 45.0, 12.0, "08:00 AM", 15),
        ("JNCT-04", "BHEL Piplani ↔ JNCT Tech Block", "Bay 1 · Main Gate", 16, 29, 42, "En Route",
         "Vikram Singh", "+91-98260-44604", 23.2530, 77.4765, round(30.0 * speed_factor, 1), "simulator", now, "#7c3aed", 350.0, 15.0, "07:50 AM", 25),
        ("JNCT-05", "Lalghati VIP Rd ↔ JNCT", "Bay 4 · North Wing", 14, 19, 42, "En Route",
         "Deepak Sharma", "+91-98260-55105", 23.2695, 77.3920, round(29.0 * speed_factor, 1), "simulator", now, "#db2777", 80.0, 14.0, "07:35 AM", 30),
        ("JNCT-06", "Karond Crossing ↔ JNCT", "Bay 2 · Admin Plaza", 9, 16, 40, "En Route",
         "Manoj Kushwaha", "+91-98260-66206", 23.2980, 77.4195, round(27.0 * speed_factor, 1), "simulator", now, "#0891b2", 110.0, 13.0, "07:55 AM", 30),
        ("JNCT-07", "Ashoka Garden ↔ JNCT", "Bay 3 · Main Gate", 7, 11, 38, "En Route",
         "Harish Dubey", "+91-98260-77307", 23.2605, 77.4410, round(26.0 * speed_factor, 1), "simulator", now, "#ea580c", 40.0, 12.0, "08:05 AM", 20),
        ("JNCT-08", "Misrod Hoshangabad Rd ↔ JNCT", "Bay 4 · South Gate", 18, 25, 45, "En Route",
         "Ramesh Yadav", "+91-98260-88408", 23.1885, 77.4565, round(33.0 * speed_factor, 1), "simulator", now, "#4f46e5", 10.0, 16.0, "07:25 AM", 30),
        ("JNCT-09", "10 No. Market Shahpura ↔ JNCT", "Bay 2 · Admin Plaza", 12, 17, 40, "En Route",
         "Santosh Chouhan", "+91-98260-99509", 23.2195, 77.4345, round(28.0 * speed_factor, 1), "simulator", now, "#16a34a", 35.0, 14.0, "08:00 AM", 25),
        ("JNCT-10", "Berasia Road ↔ JNCT Campus", "Bay 1 · Main Gate", 10, 21, 42, "En Route",
         "Kamlesh Meena", "+91-98260-10610", 23.2965, 77.4430, round(31.0 * speed_factor, 1), "simulator", now, "#9333ea", 130.0, 15.0, "07:40 AM", 30),
    ]
    conn.executemany(
        """
        INSERT INTO campus_buses
            (route_code, route_name, bay, next_eta_mins, seats_available, capacity, status,
             driver_name, driver_phone, current_lat, current_lng, speed_kmh, gps_source, last_gps_at,
             route_color, heading_deg, gps_accuracy_m, departure_time, frequency_mins)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        buses,
    )

    drivers_seed = [
        ("JNCT-01", "Rajesh Verma", "+91-98260-11201", "Morning Shift", 1),
        ("JNCT-01", "Anil Deshmukh", "+91-98260-11299", "Afternoon Shift", 0),
        ("JNCT-02", "Suresh Tiwari", "+91-98260-22402", "Morning Shift", 1),
        ("JNCT-02", "Prakash Sahu", "+91-98260-22499", "Evening Relief", 0),
        ("JNCT-03", "Mahesh Patel", "+91-98260-33503", "All-Day Shuttle", 1),
        ("JNCT-04", "Vikram Singh", "+91-98260-44604", "Morning Shift", 1),
        ("JNCT-04", "Nitin Thakur", "+91-98260-44699", "Afternoon Shift", 0),
        ("JNCT-05", "Deepak Sharma", "+91-98260-55105", "Morning Shift", 1),
        ("JNCT-06", "Manoj Kushwaha", "+91-98260-66206", "Morning Shift", 1),
        ("JNCT-07", "Harish Dubey", "+91-98260-77307", "Morning Shift", 1),
        ("JNCT-08", "Ramesh Yadav", "+91-98260-88408", "Morning Shift", 1),
        ("JNCT-09", "Santosh Chouhan", "+91-98260-99509", "Morning Shift", 1),
        ("JNCT-10", "Kamlesh Meena", "+91-98260-10610", "Morning Shift", 1),
    ]
    conn.executemany(
        "INSERT INTO bus_drivers (route_code, driver_name, driver_phone, shift_label, is_active) VALUES (?, ?, ?, ?, ?)",
        drivers_seed,
    )

    stoppages = [
        # JNCT-01
        ("JNCT-01", "MP Nagar Zone 2", 1, 23.2332, 77.4344, "DB Mall Square"),
        ("JNCT-01", "Board Office Square", 2, 23.2392, 77.4351, "Metro Junction"),
        ("JNCT-01", "Chetak Bridge", 3, 23.2465, 77.4368, "Metro Pillar 14"),
        ("JNCT-01", "Ayodhya Bypass Mod", 4, 23.2680, 77.4520, "Narmada Crossing"),
        ("JNCT-01", "JNCT Main Gate", 5, 23.2845, 77.4710, "Campus Bay 1"),
        # JNCT-02
        ("JNCT-02", "Kolar Nayapura", 1, 23.1920, 77.4120, "Kolar Main Market"),
        ("JNCT-02", "Shahpura Lake", 2, 23.2140, 77.4205, "Trilanga Gate"),
        ("JNCT-02", "Habibganj Naka", 3, 23.2380, 77.4330, "Rani Kamlapati Side"),
        ("JNCT-02", "JNCT Admin Plaza", 4, 23.2830, 77.4690, "Campus Bay 2"),
        # JNCT-03
        ("JNCT-03", "Boys Hostel Circle", 1, 23.2710, 77.4580, "Hostel Gate A"),
        ("JNCT-03", "Girls Hostel Gate", 2, 23.2765, 77.4640, "Hostel Block C"),
        ("JNCT-03", "JNCT Central Gate", 3, 23.2838, 77.4702, "Main Porch"),
        # JNCT-04
        ("JNCT-04", "BHEL Piplani", 1, 23.2460, 77.4790, "Piplani Gate"),
        ("JNCT-04", "Anand Nagar", 2, 23.2610, 77.4760, "Raisen Road"),
        ("JNCT-04", "JNCT Tech Block", 3, 23.2852, 77.4725, "Engineering Wing"),
        # JNCT-05
        ("JNCT-05", "Lalghati Square", 1, 23.2740, 77.3790, "VIP Road Start"),
        ("JNCT-05", "Nadra Bus Stand", 2, 23.2640, 77.4125, "Bhopal Junction Side"),
        ("JNCT-05", "JNCT Main Gate", 3, 23.2845, 77.4710, "Campus Bay 4"),
        # JNCT-06
        ("JNCT-06", "Karond Crossing", 1, 23.3035, 77.4120, "Karond Mandi"),
        ("JNCT-06", "Bhanpur Bridge", 2, 23.2935, 77.4360, "Ayodhya Bypass"),
        ("JNCT-06", "JNCT Admin Plaza", 3, 23.2830, 77.4690, "Campus Bay 2"),
        # JNCT-07
        ("JNCT-07", "Ashoka Garden", 1, 23.2555, 77.4365, "80 Feet Road"),
        ("JNCT-07", "Indrapuri Sector C", 2, 23.2588, 77.4560, "BHEL Gate 2"),
        ("JNCT-07", "JNCT Main Gate", 3, 23.2845, 77.4710, "Campus Bay 3"),
        # JNCT-08
        ("JNCT-08", "Misrod Square", 1, 23.1735, 77.4590, "Narmadapuram Rd"),
        ("JNCT-08", "Bagsewania Police Thana", 2, 23.2080, 77.4530, "AIIMS Road"),
        ("JNCT-08", "JNCT South Gate", 3, 23.2835, 77.4718, "Campus Bay 4"),
        # JNCT-09
        ("JNCT-09", "10 No. Market", 1, 23.2145, 77.4338, "Arera Colony"),
        ("JNCT-09", "ISBT Habibganj", 2, 23.2325, 77.4418, "ISBT Main Gate"),
        ("JNCT-09", "JNCT Admin Plaza", 3, 23.2830, 77.4690, "Campus Bay 2"),
        # JNCT-10
        ("JNCT-10", "Berasia Bus Stand", 1, 23.3045, 77.4320, "Berasia Rd"),
        ("JNCT-10", "People's Mall", 2, 23.2945, 77.4535, "Ayodhya Bypass"),
        ("JNCT-10", "JNCT Main Gate", 3, 23.2845, 77.4710, "Campus Bay 1"),
    ]
    conn.executemany(
        """
        INSERT INTO bus_stoppages (route_code, stop_name, stop_order, lat, lng, landmark)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        stoppages,
    )
    _seed_places(conn)

    conn.execute(
        "INSERT OR REPLACE INTO campus_meta (key, value) VALUES ('active_scenario', ?)",
        (scenario,),
    )
    return {"scenario": scenario, "updated_at": now}


def _enrich_bus_with_etas(
    bus_row: sqlite3.Row,
    stoppages: list[dict[str, Any]],
    student_lat: float | None = None,
    student_lng: float | None = None,
    trip_direction: str = "to_campus",
) -> dict[str, Any]:
    """Compute cumulative road-factored ETAs with trip direction and delay offset."""
    ROAD_FACTOR = 1.28
    bus = dict(bus_row)
    raw_speed = float(bus.get("speed_kmh") if bus.get("speed_kmh") is not None else 28.0)
    is_slow_traffic = raw_speed < 4.0
    effective_speed = 8.0 if is_slow_traffic else raw_speed
    delay_mins = max(0, int(bus.get("delay_mins") or 0))
    incident_status = bus.get("incident_status") or "On Time"
    if incident_status == "Breakdown":
        bus["traffic_note"] = "Breakdown / Alert"
    elif delay_mins > 0 or is_slow_traffic:
        bus["traffic_note"] = f"+{delay_mins}m Delay" if delay_mins > 0 else "Slow / Traffic"
    else:
        bus["traffic_note"] = "On Time"

    ordered_stops = list(reversed(stoppages)) if trip_direction == "to_city" else list(stoppages)
    ordered_stops = [{**s, "stop_order": idx + 1} for idx, s in enumerate(ordered_stops)]

    b_lat = float(bus["current_lat"])
    b_lng = float(bus["current_lng"])

    enriched_stops: list[dict[str, Any]] = []
    if ordered_stops:
        nearest_idx = min(
            range(len(ordered_stops)),
            key=lambda i: haversine_km(b_lat, b_lng, float(ordered_stops[i]["lat"]), float(ordered_stops[i]["lng"])),
        )
        first_road_km = haversine_km(
            b_lat, b_lng, float(ordered_stops[nearest_idx]["lat"]), float(ordered_stops[nearest_idx]["lng"])
        ) * ROAD_FACTOR

        cum_km: dict[int, float] = {nearest_idx: first_road_km}
        running_km = first_road_km
        for i in range(nearest_idx + 1, len(ordered_stops)):
            seg = haversine_km(
                float(ordered_stops[i - 1]["lat"]),
                float(ordered_stops[i - 1]["lng"]),
                float(ordered_stops[i]["lat"]),
                float(ordered_stops[i]["lng"]),
            ) * ROAD_FACTOR
            running_km += seg
            cum_km[i] = running_km

        for i, st in enumerate(ordered_stops):
            road_km = cum_km[i] if i in cum_km else (
                haversine_km(b_lat, b_lng, float(st["lat"]), float(st["lng"])) * ROAD_FACTOR
            )
            eta_mins = max(1, round((road_km / effective_speed) * 60) + delay_mins)
            stop_item = {
                **st,
                "distance_km": round(road_km, 2),
                "eta_mins": eta_mins,
                "eta_clock": _clock_after(eta_mins),
                "passed": i < nearest_idx,
            }
            if student_lat is not None and student_lng is not None:
                st_dist = haversine_km(student_lat, student_lng, float(st["lat"]), float(st["lng"])) * ROAD_FACTOR
                stop_item["student_distance_km"] = round(st_dist, 2)
            enriched_stops.append(stop_item)

        nearest_stop = enriched_stops[nearest_idx]
        final_stop = enriched_stops[-1]
        bus["next_stoppage"] = nearest_stop["stop_name"]
        bus["next_eta_mins"] = nearest_stop["eta_mins"]
        bus["next_eta_clock"] = nearest_stop["eta_clock"]
        bus["next_distance_km"] = nearest_stop["distance_km"]
        bus["destination_name"] = final_stop["stop_name"]
        bus["campus_eta_mins"] = final_stop["eta_mins"]
        bus["reach_campus_at"] = final_stop["eta_clock"]
    else:
        bus["next_stoppage"] = bus["bay"]
        bus["next_eta_clock"] = _clock_after(bus["next_eta_mins"] + delay_mins)
        bus["next_distance_km"] = 0.0
        bus["destination_name"] = "JNCT Campus" if trip_direction == "to_campus" else "City Terminal"
        bus["campus_eta_mins"] = bus["next_eta_mins"] + delay_mins
        bus["reach_campus_at"] = _clock_after(bus["campus_eta_mins"])

    if student_lat is not None and student_lng is not None:
        bus_to_student_km = haversine_km(b_lat, b_lng, student_lat, student_lng) * ROAD_FACTOR
        bus["student_distance_km"] = round(bus_to_student_km, 2)
        bus["student_eta_mins"] = max(1, round((bus_to_student_km / effective_speed) * 60) + delay_mins)
        bus["student_pickup_clock"] = _clock_after(bus["student_eta_mins"])

    bus["stoppages"] = enriched_stops
    return bus


def get_campus_overview(
    db_path: str | None = None,
    student_lat: float | None = None,
    student_lng: float | None = None,
) -> dict[str, Any]:
    """Return full real-time bus GPS state, schedules, drivers, stoppages, and nearby stores."""
    ref_lat = student_lat if student_lat is not None else JNCT_CAMPUS_LAT
    ref_lng = student_lng if student_lng is not None else JNCT_CAMPUS_LNG

    with get_conn(db_path) as conn:
        bus_rows = conn.execute("SELECT * FROM campus_buses ORDER BY route_code ASC").fetchall()
        stop_rows = conn.execute("SELECT * FROM bus_stoppages ORDER BY route_code, stop_order ASC").fetchall()
        driver_rows = conn.execute("SELECT * FROM bus_drivers ORDER BY is_active DESC, id ASC").fetchall()
        place_rows = conn.execute("SELECT * FROM nearby_places ORDER BY id ASC").fetchall()
        pass_rows = conn.execute("SELECT * FROM boarding_passes WHERE status = 'confirmed' ORDER BY id DESC").fetchall()
        meta_row = conn.execute("SELECT value FROM campus_meta WHERE key = 'active_scenario'").fetchone()
        scenario = meta_row["value"] if meta_row else "normal"
        lock_row = conn.execute("SELECT value FROM campus_meta WHERE key = 'admin_lock_enabled'").fetchone()
        admin_locked = (lock_row["value"] == "1") if lock_row else False
        dir_row = conn.execute("SELECT value FROM campus_meta WHERE key = 'trip_direction'").fetchone()
        trip_direction = dir_row["value"] if dir_row else "to_campus"

    stops_by_route: dict[str, list[dict[str, Any]]] = {}
    all_stoppages: list[dict[str, Any]] = []
    for sr in stop_rows:
        d = dict(sr)
        all_stoppages.append(d)
        stops_by_route.setdefault(d["route_code"], []).append(d)

    drivers_by_route: dict[str, list[dict[str, Any]]] = {}
    for dr in driver_rows:
        dd = dict(dr)
        dd["is_active"] = bool(dd["is_active"])
        drivers_by_route.setdefault(dd["route_code"], []).append(dd)

    passes_by_route: dict[str, int] = {}
    boarding_passes = []
    for pr in pass_rows:
        pd = dict(pr)
        boarding_passes.append(pd)
        passes_by_route[pd["route_code"]] = passes_by_route.get(pd["route_code"], 0) + 1

    buses = []
    for br in bus_rows:
        enriched = _enrich_bus_with_etas(
            br,
            stops_by_route.get(br["route_code"], []),
            student_lat=student_lat,
            student_lng=student_lng,
            trip_direction=trip_direction,
        )
        enriched["drivers"] = drivers_by_route.get(br["route_code"], [])
        enriched["waiting_passengers"] = passes_by_route.get(br["route_code"], 0)
        buses.append(enriched)
    buses.sort(key=lambda b: b.get("student_eta_mins", b["next_eta_mins"]))

    nearby_stoppages: list[dict[str, Any]] = []
    for b in buses:
        for st in b["stoppages"]:
            user_dist_km = haversine_km(ref_lat, ref_lng, float(st["lat"]), float(st["lng"]))
            nearby_stoppages.append(
                {
                    "id": st["id"],
                    "route_code": b["route_code"],
                    "route_color": b["route_color"],
                    "driver_name": b["driver_name"],
                    "driver_phone": b["driver_phone"],
                    "departure_time": b["departure_time"],
                    "frequency_mins": b["frequency_mins"],
                    "stop_name": st["stop_name"],
                    "landmark": st["landmark"],
                    "lat": st["lat"],
                    "lng": st["lng"],
                    "bus_eta_mins": st["eta_mins"],
                    "bus_eta_clock": st["eta_clock"],
                    "crowd_status": b.get("crowd_status", "Seats Available"),
                    "reach_campus_at": b["reach_campus_at"],
                    "campus_eta_mins": b["campus_eta_mins"],
                    "bus_distance_km": st["distance_km"],
                    "user_distance_km": round(user_dist_km, 2),
                    "user_walk_mins": max(1, round((user_dist_km / 4.5) * 60)),
                }
            )
    nearby_stoppages.sort(key=lambda s: s["user_distance_km"])

    nearby_places: list[dict[str, Any]] = []
    for pr in place_rows:
        p = dict(pr)
        p["distance_km"] = round(haversine_km(ref_lat, ref_lng, float(p["lat"]), float(p["lng"])), 2)
        nearby_places.append(p)
    nearby_places.sort(key=lambda p: p["distance_km"])

    live_gps_count = sum(1 for b in buses if b["gps_source"] == "phone_gps")
    next_bus = buses[0] if buses else None
    nearest_stop = nearby_stoppages[0] if nearby_stoppages else None

    return {
        "scenario": scenario,
        "admin_locked": admin_locked,
        "trip_direction": trip_direction,
        "reference_point": {
            "lat": ref_lat,
            "lng": ref_lng,
            "is_user_gps": student_lat is not None and student_lng is not None,
        },
        "summary": {
            "total_buses": len(buses),
            "total_drivers": len(driver_rows),
            "live_gps_buses": live_gps_count,
            "total_stoppages": len(all_stoppages),
            "total_places": len(nearby_places),
            "active_incidents": sum(1 for b in buses if (b.get("incident_status") or "On Time") != "On Time"),
            "active_passes": len(boarding_passes),
            "next_bus": next_bus,
            "nearest_stoppage": nearest_stop,
        },
        "campus_buses": buses,
        "bus_stoppages": all_stoppages,
        "nearby_stoppages": nearby_stoppages,
        "nearby_places": nearby_places,
        "boarding_passes": boarding_passes,
    }


def query_campus_buses(
    route_filter: str | None = None,
    driver_filter: str | None = None,
    stoppage_filter: str | None = None,
    student_lat: float | None = None,
    student_lng: float | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Return campus bus routes with driver info, timings, live GPS coords, and ETAs."""
    overview = get_campus_overview(db_path=db_path, student_lat=student_lat, student_lng=student_lng)
    buses = overview["campus_buses"]
    if route_filter:
        needle = route_filter.strip().lower()
        buses = [b for b in buses if needle in b["route_name"].lower() or needle in b["route_code"].lower()]
    if driver_filter:
        d_needle = driver_filter.strip().lower()
        buses = [b for b in buses if d_needle in b["driver_name"].lower()]
    if stoppage_filter:
        s_needle = stoppage_filter.strip().lower()
        buses = [
            b for b in buses
            if any(
                s_needle in st["stop_name"].lower() or s_needle in (st.get("landmark") or "").lower()
                for st in b["stoppages"]
            )
        ]
    return buses


def query_nearby_stoppages(
    max_distance_km: float = 15.0,
    student_lat: float | None = None,
    student_lng: float | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Return closest bus stoppages and arriving buses around the student's GPS location."""
    overview = get_campus_overview(db_path=db_path, student_lat=student_lat, student_lng=student_lng)
    return [s for s in overview["nearby_stoppages"] if s["user_distance_km"] <= float(max_distance_km)][:8]


def query_nearby_places(
    category: str | None = None,
    student_lat: float | None = None,
    student_lng: float | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Return nearby stores, medical shops, cafes, and landmarks."""
    overview = get_campus_overview(db_path=db_path, student_lat=student_lat, student_lng=student_lng)
    places = overview["nearby_places"]
    if category:
        cat = category.strip().lower()
        places = [p for p in places if cat in p["category"].lower() or cat in p["name"].lower()]
    return places[:10]


def update_bus_gps(
    route_code: str,
    lat: float,
    lng: float,
    speed_kmh: float | None = None,
    gps_source: str = "phone_gps",
    heading_deg: float | None = None,
    gps_accuracy_m: float | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Update live GPS location, heading, accuracy, and speed of a bus."""
    code = route_code.strip().upper()
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        if not row:
            raise ValueError(f"Bus '{code}' not found.")
        speed = float(speed_kmh) if speed_kmh is not None and float(speed_kmh) > 0 else float(row["speed_kmh"])
        new_lat = float(lat)
        new_lng = float(lng)
        old_lat = float(row["current_lat"])
        old_lng = float(row["current_lng"])
        if heading_deg is not None:
            heading = float(heading_deg)
        elif abs(new_lat - old_lat) > 0.00002 or abs(new_lng - old_lng) > 0.00002:
            heading = _bearing_deg(old_lat, old_lng, new_lat, new_lng)
        else:
            heading = float(row["heading_deg"]) if "heading_deg" in row.keys() else 45.0
        accuracy = float(gps_accuracy_m) if gps_accuracy_m is not None else 12.0

        conn.execute(
            """
            UPDATE campus_buses
            SET current_lat = ?, current_lng = ?, speed_kmh = ?, gps_source = ?, last_gps_at = ?,
                status = 'Live GPS', heading_deg = ?, gps_accuracy_m = ?
            WHERE route_code = ?
            """,
            (new_lat, new_lng, speed, gps_source, _now_iso(), heading, accuracy, code),
        )
        stops = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bus_stoppages WHERE route_code = ? ORDER BY stop_order ASC", (code,)
            ).fetchall()
        ]
        updated = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        enriched = _enrich_bus_with_etas(updated, stops)
        conn.execute("UPDATE campus_buses SET next_eta_mins = ? WHERE route_code = ?", (enriched["next_eta_mins"], code))
    return enriched


def simulate_bus_step(route_code: str | None = None, db_path: str | None = None) -> list[dict[str, Any]]:
    """Advance buses smoothly toward their next stoppage for live map demonstrations."""
    with get_conn(db_path) as conn:
        query = "SELECT * FROM campus_buses"
        params: list[Any] = []
        if route_code:
            query += " WHERE route_code = ?"
            params.append(route_code.strip().upper())
        buses = conn.execute(query, params).fetchall()

        for bus in buses:
            stops = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM bus_stoppages WHERE route_code = ? ORDER BY stop_order ASC",
                    (bus["route_code"],),
                ).fetchall()
            ]
            if not stops:
                continue
            b_lat = float(bus["current_lat"])
            b_lng = float(bus["current_lng"])

            closest_idx = min(
                range(len(stops)),
                key=lambda i: haversine_km(b_lat, b_lng, float(stops[i]["lat"]), float(stops[i]["lng"])),
            )
            dist_to_closest = haversine_km(b_lat, b_lng, float(stops[closest_idx]["lat"]), float(stops[closest_idx]["lng"]))
            target_idx = (closest_idx + 1) % len(stops) if dist_to_closest < 0.25 else closest_idx
            t_lat = float(stops[target_idx]["lat"])
            t_lng = float(stops[target_idx]["lng"])

            new_lat = b_lat + (t_lat - b_lat) * 0.22
            new_lng = b_lng + (t_lng - b_lng) * 0.22
            heading = _bearing_deg(b_lat, b_lng, t_lat, t_lng)
            conn.execute(
                """
                UPDATE campus_buses
                SET current_lat = ?, current_lng = ?, heading_deg = ?, gps_source = 'simulator', last_gps_at = ?, status = 'En Route'
                WHERE route_code = ?
                """,
                (round(new_lat, 6), round(new_lng, 6), heading, _now_iso(), bus["route_code"]),
            )
    return query_campus_buses(db_path=db_path)


def upsert_bus_driver(
    route_code: str,
    route_name: str,
    driver_name: str,
    driver_phone: str = "+91-98000-00000",
    bay: str = "Bay 1 · Main Gate",
    capacity: int = 42,
    seats_available: int = 20,
    speed_kmh: float = 28.0,
    status: str = "En Route",
    route_color: str = "#2563eb",
    departure_time: str = "08:00 AM",
    frequency_mins: int = 30,
    current_lat: float | None = None,
    current_lng: float | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Create or customize a bus, schedule timing, and assigned driver."""
    code = route_code.strip().upper()
    if not code or not route_name.strip() or not driver_name.strip():
        raise ValueError("Route code, route name, and driver name are required.")

    with get_conn(db_path) as conn:
        existing = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        lat = float(current_lat) if current_lat is not None else (float(existing["current_lat"]) if existing else 23.2620)
        lng = float(current_lng) if current_lng is not None else (float(existing["current_lng"]) if existing else 77.4450)
        if existing:
            conn.execute(
                """
                UPDATE campus_buses
                SET route_name = ?, bay = ?, seats_available = ?, capacity = ?, status = ?,
                    driver_name = ?, driver_phone = ?, speed_kmh = ?, route_color = ?,
                    departure_time = ?, frequency_mins = ?,
                    current_lat = ?, current_lng = ?, last_gps_at = ?
                WHERE route_code = ?
                """,
                (
                    route_name.strip(),
                    bay.strip() or "Bay 1",
                    int(seats_available),
                    int(capacity),
                    status.strip() or "En Route",
                    driver_name.strip(),
                    driver_phone.strip() or "+91-98000-00000",
                    max(5.0, float(speed_kmh)),
                    route_color.strip() or "#2563eb",
                    departure_time.strip() or "08:00 AM",
                    max(5, int(frequency_mins)),
                    lat,
                    lng,
                    _now_iso(),
                    code,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO campus_buses
                    (route_code, route_name, bay, next_eta_mins, seats_available, capacity, status,
                     driver_name, driver_phone, current_lat, current_lng, speed_kmh, gps_source, last_gps_at,
                     route_color, departure_time, frequency_mins)
                VALUES (?, ?, ?, 5, ?, ?, ?, ?, ?, ?, ?, ?, 'custom', ?, ?, ?, ?)
                """,
                (
                    code,
                    route_name.strip(),
                    bay.strip() or "Bay 1",
                    int(seats_available),
                    int(capacity),
                    status.strip() or "En Route",
                    driver_name.strip(),
                    driver_phone.strip() or "+91-98000-00000",
                    lat,
                    lng,
                    max(5.0, float(speed_kmh)),
                    _now_iso(),
                    route_color.strip() or "#2563eb",
                    departure_time.strip() or "08:00 AM",
                    max(5, int(frequency_mins)),
                ),
            )
        row = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        # Keep bus_drivers active driver synced
        active_drv = conn.execute(
            "SELECT id FROM bus_drivers WHERE route_code = ? AND is_active = 1", (code,)
        ).fetchone()
        if active_drv:
            conn.execute(
                "UPDATE bus_drivers SET driver_name = ?, driver_phone = ? WHERE id = ?",
                (driver_name.strip(), driver_phone.strip() or "+91-98000-00000", active_drv["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO bus_drivers (route_code, driver_name, driver_phone, shift_label, is_active) VALUES (?, ?, ?, 'Primary Shift', 1)",
                (code, driver_name.strip(), driver_phone.strip() or "+91-98000-00000"),
            )

        stops = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bus_stoppages WHERE route_code = ? ORDER BY stop_order ASC", (code,)
            ).fetchall()
        ]
        # Auto-create start + campus destination stops if brand new custom bus has none yet
        if not existing and not stops:
            start_label = route_name.split("↔")[0].strip() if "↔" in route_name else f"{code} Start"
            conn.executemany(
                "INSERT INTO bus_stoppages (route_code, stop_name, stop_order, lat, lng, landmark) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (code, start_label, 1, lat, lng, "Starting Point"),
                    (code, "JNCT Main Gate", 2, JNCT_CAMPUS_LAT, JNCT_CAMPUS_LNG, "Campus Arrival"),
                ],
            )
            stops = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM bus_stoppages WHERE route_code = ? ORDER BY stop_order ASC", (code,)
                ).fetchall()
            ]
        drivers = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bus_drivers WHERE route_code = ? ORDER BY is_active DESC, id ASC", (code,)
            ).fetchall()
        ]
    enriched = _enrich_bus_with_etas(row, stops)
    enriched["drivers"] = drivers
    return enriched


def add_bus_driver(
    route_code: str,
    driver_name: str,
    driver_phone: str = "+91-98000-00000",
    shift_label: str = "Shift Driver",
    make_active: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Assign an additional driver (e.g., Afternoon Shift / Relief Driver) to a bus."""
    code = route_code.strip().upper()
    if not driver_name.strip():
        raise ValueError("Driver name is required.")
    with get_conn(db_path) as conn:
        bus = conn.execute("SELECT route_code FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        if not bus:
            raise ValueError(f"Bus '{code}' not found.")
        if make_active:
            conn.execute("UPDATE bus_drivers SET is_active = 0 WHERE route_code = ?", (code,))
            conn.execute(
                "UPDATE campus_buses SET driver_name = ?, driver_phone = ? WHERE route_code = ?",
                (driver_name.strip(), driver_phone.strip() or "+91-98000-00000", code),
            )
        cur = conn.execute(
            "INSERT INTO bus_drivers (route_code, driver_name, driver_phone, shift_label, is_active) VALUES (?, ?, ?, ?, ?)",
            (code, driver_name.strip(), driver_phone.strip() or "+91-98000-00000", shift_label.strip() or "Shift Driver", 1 if make_active else 0),
        )
        row = conn.execute("SELECT * FROM bus_drivers WHERE id = ?", (cur.lastrowid,)).fetchone()
    d = dict(row)
    d["is_active"] = bool(d["is_active"])
    return d


def set_active_driver(driver_id: int, db_path: str | None = None) -> dict[str, Any]:
    """Switch which assigned driver is currently driving the bus."""
    with get_conn(db_path) as conn:
        drv = conn.execute("SELECT * FROM bus_drivers WHERE id = ?", (int(driver_id),)).fetchone()
        if not drv:
            raise ValueError(f"Driver ID {driver_id} not found.")
        code = drv["route_code"]
        conn.execute("UPDATE bus_drivers SET is_active = 0 WHERE route_code = ?", (code,))
        conn.execute("UPDATE bus_drivers SET is_active = 1 WHERE id = ?", (int(driver_id),))
        conn.execute(
            "UPDATE campus_buses SET driver_name = ?, driver_phone = ? WHERE route_code = ?",
            (drv["driver_name"], drv["driver_phone"], code),
        )
        updated = conn.execute("SELECT * FROM bus_drivers WHERE id = ?", (int(driver_id),)).fetchone()
    d = dict(updated)
    d["is_active"] = True
    return d


def delete_bus_driver(driver_id: int, db_path: str | None = None) -> dict[str, int]:
    """Remove a driver entry from a bus (cannot remove the last active driver if only 1 exists)."""
    with get_conn(db_path) as conn:
        drv = conn.execute("SELECT * FROM bus_drivers WHERE id = ?", (int(driver_id),)).fetchone()
        if not drv:
            raise ValueError(f"Driver ID {driver_id} not found.")
        count = conn.execute("SELECT COUNT(*) AS cnt FROM bus_drivers WHERE route_code = ?", (drv["route_code"],)).fetchone()["cnt"]
        if count <= 1:
            raise ValueError("Cannot remove the only assigned driver on this bus.")
        conn.execute("DELETE FROM bus_drivers WHERE id = ?", (int(driver_id),))
        if drv["is_active"]:
            nxt = conn.execute("SELECT * FROM bus_drivers WHERE route_code = ? ORDER BY id ASC LIMIT 1", (drv["route_code"],)).fetchone()
            if nxt:
                conn.execute("UPDATE bus_drivers SET is_active = 1 WHERE id = ?", (nxt["id"],))
                conn.execute(
                    "UPDATE campus_buses SET driver_name = ?, driver_phone = ? WHERE route_code = ?",
                    (nxt["driver_name"], nxt["driver_phone"], drv["route_code"]),
                )
    return {"deleted_id": int(driver_id)}


def delete_bus(route_code: str, db_path: str | None = None) -> dict[str, str]:
    """Delete a bus route and its associated stoppages."""
    code = route_code.strip().upper()
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM campus_buses WHERE route_code = ?", (code,))
        if cur.rowcount == 0:
            raise ValueError(f"Bus '{code}' not found.")
    return {"deleted": code}


def upsert_stoppage(
    route_code: str,
    stop_name: str,
    lat: float,
    lng: float,
    stop_order: int = 1,
    landmark: str = "",
    stop_id: int | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Create or customize a bus stoppage along a route."""
    code = route_code.strip().upper()
    if not stop_name.strip():
        raise ValueError("Stoppage name is required.")

    with get_conn(db_path) as conn:
        bus = conn.execute("SELECT route_code FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        if not bus:
            raise ValueError(f"Bus route '{code}' does not exist.")

        if stop_id is not None:
            conn.execute(
                """
                UPDATE bus_stoppages
                SET route_code = ?, stop_name = ?, stop_order = ?, lat = ?, lng = ?, landmark = ?
                WHERE id = ?
                """,
                (code, stop_name.strip(), int(stop_order), float(lat), float(lng), landmark.strip(), int(stop_id)),
            )
            row = conn.execute("SELECT * FROM bus_stoppages WHERE id = ?", (int(stop_id),)).fetchone()
            if not row:
                raise ValueError(f"Stoppage ID {stop_id} not found.")
        else:
            cur = conn.execute(
                """
                INSERT INTO bus_stoppages (route_code, stop_name, stop_order, lat, lng, landmark)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (code, stop_name.strip(), int(stop_order), float(lat), float(lng), landmark.strip()),
            )
            row = conn.execute("SELECT * FROM bus_stoppages WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def delete_stoppage(stop_id: int, db_path: str | None = None) -> dict[str, int]:
    """Delete a stoppage by ID."""
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM bus_stoppages WHERE id = ?", (int(stop_id),))
        if cur.rowcount == 0:
            raise ValueError(f"Stoppage ID {stop_id} not found.")
    return {"deleted_id": int(stop_id)}


def upsert_place(
    name: str,
    lat: float,
    lng: float,
    category: str = "store",
    open_hours: str = "08:00 AM - 10:00 PM",
    notes: str = "",
    place_id: int | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Add or customize a nearby store, pharmacy, food corner, or landmark."""
    if not name.strip():
        raise ValueError("Store or place name is required.")
    with get_conn(db_path) as conn:
        if place_id is not None:
            conn.execute(
                """
                UPDATE nearby_places
                SET name = ?, category = ?, lat = ?, lng = ?, open_hours = ?, notes = ?
                WHERE id = ?
                """,
                (name.strip(), category.strip() or "store", float(lat), float(lng), open_hours.strip(), notes.strip(), int(place_id)),
            )
            row = conn.execute("SELECT * FROM nearby_places WHERE id = ?", (int(place_id),)).fetchone()
            if not row:
                raise ValueError(f"Place ID {place_id} not found.")
        else:
            cur = conn.execute(
                "INSERT INTO nearby_places (name, category, lat, lng, open_hours, notes) VALUES (?, ?, ?, ?, ?, ?)",
                (name.strip(), category.strip() or "store", float(lat), float(lng), open_hours.strip(), notes.strip()),
            )
            row = conn.execute("SELECT * FROM nearby_places WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def delete_place(place_id: int, db_path: str | None = None) -> dict[str, int]:
    """Delete a nearby store or place."""
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM nearby_places WHERE id = ?", (int(place_id),))
        if cur.rowcount == 0:
            raise ValueError(f"Place ID {place_id} not found.")
    return {"deleted_id": int(place_id)}


def update_bus_crowd(
    route_code: str,
    crowd_status: str,
    seats_available: int | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Update live crowd / seat availability badge for a bus."""
    valid = ("Seats Available", "Filling Fast", "Standing Only", "Bus Full")
    if crowd_status not in valid:
        raise ValueError(f"Crowd status must be one of: {', '.join(valid)}")
    code = route_code.strip().upper()
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        if not row:
            raise ValueError(f"Bus '{code}' not found.")
        if seats_available is not None:
            seats = max(0, min(int(row["capacity"]), int(seats_available)))
        elif crowd_status == "Bus Full":
            seats = 0
        elif crowd_status == "Standing Only":
            seats = 2
        elif crowd_status == "Filling Fast":
            seats = max(4, min(8, int(row["capacity"]) // 4))
        else:
            seats = max(12, int(row["capacity"]) // 2)

        conn.execute(
            "UPDATE campus_buses SET crowd_status = ?, seats_available = ?, last_gps_at = ? WHERE route_code = ?",
            (crowd_status, seats, _now_iso(), code),
        )
        updated = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        stops = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bus_stoppages WHERE route_code = ? ORDER BY stop_order ASC", (code,)
            ).fetchall()
        ]
    return _enrich_bus_with_etas(updated, stops)


def is_admin_locked(db_path: str | None = None) -> bool:
    """Return True when presenter demo lock is active."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT value FROM campus_meta WHERE key = 'admin_lock_enabled'").fetchone()
        return (row["value"] == "1") if row else False


def set_admin_lock(locked: bool, db_path: str | None = None) -> bool:
    """Enable or disable presenter demo lock."""
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO campus_meta (key, value) VALUES ('admin_lock_enabled', ?)",
            ("1" if locked else "0",),
        )
    return locked


def switch_scenario(scenario: str, db_path: str | None = None) -> dict[str, Any]:
    """Switch live bus fleet simulation scenario."""
    with get_conn(db_path) as conn:
        return seed_scenario(conn, scenario)


def set_trip_direction(direction: str, db_path: str | None = None) -> str:
    """Switch trip direction ('to_campus' for morning pickup, 'to_city' for evening return)."""
    if direction not in ("to_campus", "to_city"):
        raise ValueError("Direction must be 'to_campus' or 'to_city'.")
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO campus_meta (key, value) VALUES ('trip_direction', ?)",
            (direction,),
        )
    return direction


def update_bus_incident(
    route_code: str,
    incident_status: str = "On Time",
    delay_mins: int = 0,
    incident_note: str = "",
    db_path: str | None = None,
) -> dict[str, Any]:
    """Update bus delay or breakdown status."""
    valid = ("On Time", "Delayed", "Breakdown")
    if incident_status not in valid:
        raise ValueError(f"Incident status must be one of: {', '.join(valid)}")
    code = route_code.strip().upper()
    delay = 0 if incident_status == "On Time" else max(0, int(delay_mins))
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        if not row:
            raise ValueError(f"Bus '{code}' not found.")
        conn.execute(
            """
            UPDATE campus_buses
            SET incident_status = ?, delay_mins = ?, incident_note = ?, last_gps_at = ?
            WHERE route_code = ?
            """,
            (incident_status, delay, incident_note.strip(), _now_iso(), code),
        )
        updated = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        stops = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bus_stoppages WHERE route_code = ? ORDER BY stop_order ASC", (code,)
            ).fetchall()
        ]
    return _enrich_bus_with_etas(updated, stops)


def create_boarding_pass(
    route_code: str,
    stop_name: str,
    student_name: str = "Student",
    db_path: str | None = None,
) -> dict[str, Any]:
    """Reserve 1 seat on a bus and issue a digital boarding pass."""
    code = route_code.strip().upper()
    with get_conn(db_path) as conn:
        bus = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (code,)).fetchone()
        if not bus:
            raise ValueError(f"Bus '{code}' not found.")
        if (bus["incident_status"] or "On Time") == "Breakdown":
            raise ValueError(f"{code} currently has a breakdown alert. Please choose an alternate bus.")
        if int(bus["seats_available"]) <= 0:
            raise ValueError(f"{code} is currently full.")

        new_seats = max(0, int(bus["seats_available"]) - 1)
        new_crowd = "Bus Full" if new_seats == 0 else ("Filling Fast" if new_seats <= 6 else bus["crowd_status"])
        conn.execute(
            "UPDATE campus_buses SET seats_available = ?, crowd_status = ?, last_gps_at = ? WHERE route_code = ?",
            (new_seats, new_crowd, _now_iso(), code),
        )
        next_num = conn.execute("SELECT COALESCE(MAX(id), 100) + 101 AS nxt FROM boarding_passes").fetchone()["nxt"]
        pass_code = f"BP-{next_num}"
        now = _now_iso()
        conn.execute(
            """
            INSERT INTO boarding_passes (pass_code, route_code, stop_name, student_name, status, created_at)
            VALUES (?, ?, ?, ?, 'confirmed', ?)
            """,
            (pass_code, code, stop_name.strip() or bus["bay"], student_name.strip() or "Student", now),
        )
        p_row = conn.execute("SELECT * FROM boarding_passes WHERE pass_code = ?", (pass_code,)).fetchone()
    result = dict(p_row)
    result["seats_available"] = new_seats
    return result


def cancel_boarding_pass(pass_code: str, db_path: str | None = None) -> dict[str, Any]:
    """Cancel a confirmed boarding pass and restore 1 seat."""
    code = pass_code.strip().upper()
    with get_conn(db_path) as conn:
        p_row = conn.execute("SELECT * FROM boarding_passes WHERE pass_code = ?", (code,)).fetchone()
        if not p_row:
            raise ValueError(f"Boarding pass '{code}' not found.")
        if p_row["status"] == "cancelled":
            return dict(p_row)
        conn.execute("UPDATE boarding_passes SET status = 'cancelled' WHERE pass_code = ?", (code,))
        bus = conn.execute("SELECT * FROM campus_buses WHERE route_code = ?", (p_row["route_code"],)).fetchone()
        if bus:
            restored = min(int(bus["capacity"]), int(bus["seats_available"]) + 1)
            crowd = "Seats Available" if restored > 6 else ("Filling Fast" if restored > 0 else "Bus Full")
            conn.execute(
                "UPDATE campus_buses SET seats_available = ?, crowd_status = ? WHERE route_code = ?",
                (restored, crowd, p_row["route_code"]),
            )
        updated = conn.execute("SELECT * FROM boarding_passes WHERE pass_code = ?", (code,)).fetchone()
    return dict(updated)


def suggest_alternate_buses(
    broken_route_code: str,
    student_lat: float | None = None,
    student_lng: float | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Recommend healthy alternate buses sorted by proximity and seats available."""
    code = broken_route_code.strip().upper()
    overview = get_campus_overview(db_path=db_path, student_lat=student_lat, student_lng=student_lng)
    healthy = [
        b for b in overview["campus_buses"]
        if b["route_code"] != code and (b.get("incident_status") or "On Time") != "Breakdown" and b["seats_available"] > 0
    ]
    return healthy[:3]
