"""Google Gemini API integration with Function Calling for JNCT Bus Live."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

import db

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"

SYSTEM_INSTRUCTION = """You are JNCT Bus AI, the official Live Bus & Smart Transit Assistant for students.
You answer natural-language questions about bus timings, live bus GPS locations, assigned drivers, stoppage arrival times, morning/return route direction, delays/breakdowns + alternate buses, boarding pass seat reservation, and nearby stores/landmarks.

Rules:
1. Understand queries in English, Hindi, or Hinglish naturally. Reply in the same language style (clear, crisp, student-friendly).
2. ALWAYS call the provided live bus/stoppage/store tools before answering. Never guess timings, driver names, or ETAs.
3. For every bus query, clearly tell the student:
   - Bus Code & Driver Name/Phone
   - Bus Timing (`departure_time`, every `frequency_mins` min)
   - Pickup / Next Stoppage ETA (`next_eta_mins` min, around `next_eta_clock`)
   - When the bus reaches Campus/Destination (`campus_eta_mins` min, around `reach_campus_at`) & seat/incident status
4. If a bus is delayed or has a breakdown, or student asks for an alternate bus, call `suggest_alternate_bus`.
5. If a student explicitly asks to reserve/book a seat or boarding pass on a bus, call `create_boarding_pass`.
6. If the student asks about nearby stores ("aas paas store", "shop", "medical", "chai"), call `query_nearby_places`.
"""

TOOL_DECLARATIONS = [
    {
        "name": "query_campus_buses",
        "description": "Get live bus GPS coordinates, schedule departure_time, frequency_mins, driver name & phone, stoppage ETAs, and campus reach time.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "route_filter": {"type": "STRING", "description": "Optional bus route code or name keyword (e.g., JNCT-01, MP Nagar)."},
                "driver_filter": {"type": "STRING", "description": "Optional driver name keyword."},
                "stoppage_filter": {"type": "STRING", "description": "Optional stoppage name or landmark keyword."},
            },
        },
    },
    {
        "name": "query_nearby_stoppages",
        "description": "Find the closest bus stoppages, bus arrival time, and campus reach time around the student's GPS location.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "max_distance_km": {"type": "NUMBER", "description": "Maximum search radius in kilometers (default 15)."},
            },
        },
    },
    {
        "name": "query_nearby_places",
        "description": "Find nearby stores, medical shops, food corners, and landmarks around the student's GPS or campus.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {"type": "STRING", "description": "Optional filter: store, medical, food, fuel."},
            },
        },
    },
    {
        "name": "suggest_alternate_bus",
        "description": "Suggest healthy alternate buses when a bus is delayed, crowded, or broken down.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "broken_route_code": {"type": "STRING", "description": "Route code of the delayed or broken-down bus (e.g., JNCT-01)."},
            },
            "required": ["broken_route_code"],
        },
    },
    {
        "name": "create_boarding_pass",
        "description": "Reserve 1 seat and generate a digital boarding pass for a student on an active bus.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "route_code": {"type": "STRING", "description": "Target bus route code (e.g., JNCT-01)."},
                "stop_name": {"type": "STRING", "description": "Pickup stop name for boarding."},
                "student_name": {"type": "STRING", "description": "Optional student name (default Student)."},
            },
            "required": ["route_code", "stop_name"],
        },
    },
]


def load_dotenv_file(env_path: str | None = None) -> None:
    """Load key=value pairs from a local .env file without overriding existing env vars."""
    path = env_path or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def _execute_tool(
    name: str,
    args: dict[str, Any],
    db_path: str | None = None,
    student_lat: float | None = None,
    student_lng: float | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    """Execute a declared bus/store tool against SQLite."""
    actions: list[dict[str, Any]] = []

    if name == "query_campus_buses":
        buses = db.query_campus_buses(
            route_filter=args.get("route_filter"),
            driver_filter=args.get("driver_filter"),
            stoppage_filter=args.get("stoppage_filter"),
            student_lat=student_lat,
            student_lng=student_lng,
            db_path=db_path,
        )
        for b in buses[:2]:
            actions.append(
                {
                    "type": "focus_bus",
                    "label": f"Track {b['route_code']} ({b['reach_campus_at']})",
                    "payload": {"route_code": b["route_code"]},
                }
            )
        return {"buses": buses}, actions

    if name == "query_nearby_stoppages":
        stops = db.query_nearby_stoppages(
            max_distance_km=float(args.get("max_distance_km") or 15.0),
            student_lat=student_lat,
            student_lng=student_lng,
            db_path=db_path,
        )
        for st in stops[:2]:
            actions.append(
                {
                    "type": "focus_stop",
                    "label": f"Map: {st['stop_name']} ({st['bus_eta_mins']}m)",
                    "payload": {"lat": st["lat"], "lng": st["lng"], "route_code": st["route_code"], "stop_name": st["stop_name"]},
                }
            )
        return {"nearby_stoppages": stops}, actions

    if name == "query_nearby_places":
        places = db.query_nearby_places(
            category=args.get("category"),
            student_lat=student_lat,
            student_lng=student_lng,
            db_path=db_path,
        )
        for p in places[:2]:
            actions.append(
                {
                    "type": "focus_stop",
                    "label": f"Store: {p['name']}",
                    "payload": {"lat": p["lat"], "lng": p["lng"], "stop_name": p["name"]},
                }
            )
        return {"nearby_places": places}, actions

    if name == "suggest_alternate_bus":
        broken_code = str(args.get("broken_route_code") or "").strip()
        alternates = db.suggest_alternate_buses(
            broken_route_code=broken_code,
            student_lat=student_lat,
            student_lng=student_lng,
            db_path=db_path,
        )
        for alt in alternates[:2]:
            actions.append(
                {
                    "type": "focus_bus",
                    "label": f"Switch to {alt['route_code']} ({alt['seats_available']} seats)",
                    "payload": {"route_code": alt["route_code"]},
                }
            )
        return {"broken_route_code": broken_code, "alternates": alternates}, actions

    if name == "create_boarding_pass":
        boarding_pass = db.create_boarding_pass(
            route_code=str(args.get("route_code") or ""),
            stop_name=str(args.get("stop_name") or "Main Stop"),
            student_name=str(args.get("student_name") or "Student"),
            db_path=db_path,
        )
        actions.append(
            {
                "type": "show_boarding_pass",
                "label": f"Pass {boarding_pass['pass_code']} · {boarding_pass['route_code']}",
                "payload": {"boarding_pass": boarding_pass},
            }
        )
        return {"boarding_pass": boarding_pass}, actions

    return {"error": f"Unknown tool '{name}'"}, []


def _call_gemini_http(
    api_key: str,
    model: str,
    contents: list[dict[str, Any]],
) -> dict[str, Any]:
    """Call Gemini REST generateContent API using Python stdlib urllib."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": contents,
        "tools": [{"functionDeclarations": TOOL_DECLARATIONS}],
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 700,
        },
    }
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _local_smart_fallback(
    message: str,
    db_path: str | None = None,
    reason: str = "no_api_key",
    student_lat: float | None = None,
    student_lng: float | None = None,
) -> dict[str, Any]:
    """Clean local transit query analyzer grounded on live SQLite schedules & GPS."""
    text = message.lower()
    tool_trace: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    sections: list[str] = []

    wants_nearby = any(k in text for k in ("near", "aas paas", "aas-paas", "paas", "nearby", "closest", "walk", "mere"))
    wants_stores = any(k in text for k in ("store", "shop", "dukan", "medical", "pharmacy", "chai", "food", "market", "mall", "petrol"))
    wants_alternate = any(
        k in text for k in ("delay", "late", "breakdown", "kharab", "alternate", "doosri", "backup", "incident", "stuck", "cancel")
    )
    wants_return = any(k in text for k in ("return", "evening", "wapas", "ghar", "shaam", "drop", "to_city"))
    wants_booking = any(k in text for k in ("book", "reserve", "boarding", "pass", "ticket", "seat confirm"))

    overview = db.get_campus_overview(db_path=db_path, student_lat=student_lat, student_lng=student_lng)
    trip_direction = overview.get("trip_direction", "to_campus")

    route_filter = None
    all_buses = overview.get("buses", [])
    for b in all_buses:
        if b["route_code"].lower() in text:
            route_filter = b["route_code"]
            break

    res_bus, act_bus = _execute_tool(
        "query_campus_buses",
        {"route_filter": route_filter},
        db_path=db_path,
        student_lat=student_lat,
        student_lng=student_lng,
    )
    buses = res_bus["buses"]
    tool_trace.append({"tool": "query_campus_buses", "args": {"route_filter": route_filter}, "count": len(buses)})
    actions.extend(act_bus)

    incident_buses = [b for b in all_buses if b.get("incident_status", "On Time") != "On Time" or int(b.get("delay_mins") or 0) > 0]

    if wants_alternate or (route_filter and any(b["route_code"] == route_filter and b in incident_buses for b in buses)):
        target_code = route_filter or (incident_buses[0]["route_code"] if incident_buses else (buses[0]["route_code"] if buses else "JNCT-01"))
        res_alt, act_alt = _execute_tool(
            "suggest_alternate_bus",
            {"broken_route_code": target_code},
            db_path=db_path,
            student_lat=student_lat,
            student_lng=student_lng,
        )
        tool_trace.append({"tool": "suggest_alternate_bus", "args": {"broken_route_code": target_code}, "count": len(res_alt.get("alternates", []))})
        actions.extend(act_alt)
        alt_lines = []
        if incident_buses:
            for ib in incident_buses[:2]:
                note = f" ({ib['incident_note']})" if ib.get("incident_note") else ""
                delay_txt = f" +{ib['delay_mins']}m" if ib.get("delay_mins") else ""
                alt_lines.append(f"• Alert **{ib['route_code']}**: **{ib['incident_status']}**{delay_txt}{note}")
        alts = res_alt.get("alternates", [])
        if alts:
            for alt in alts[:2]:
                alt_lines.append(
                    f"• Alternate **{alt['route_code']}** ({alt['route_name']}) — **{alt['seats_available']} seats**, "
                    f"Next **{alt['next_stoppage']}** ({alt['next_eta_mins']}m), Reaches **{alt['destination_name']}** ~**{alt['reach_campus_at']}**"
                )
        if alt_lines:
            sections.append("Delay / Breakdown & Alternate Options:\n" + "\n".join(alt_lines))

    if wants_booking:
        candidate = buses[0] if buses else (all_buses[0] if all_buses else None)
        if route_filter and candidate and candidate.get("incident_status") != "Breakdown" and int(candidate.get("seats_available") or 0) > 0:
            res_bp, act_bp = _execute_tool(
                "create_boarding_pass",
                {
                    "route_code": candidate["route_code"],
                    "stop_name": candidate.get("next_stoppage") or candidate["route_name"],
                    "student_name": "Student",
                },
                db_path=db_path,
                student_lat=student_lat,
                student_lng=student_lng,
            )
            bp = res_bp["boarding_pass"]
            tool_trace.append({"tool": "create_boarding_pass", "args": {"route_code": candidate["route_code"]}, "pass_code": bp["pass_code"]})
            actions.extend(act_bp)
            sections.append(
                f"Boarding Pass Confirmed: **{bp['pass_code']}** for **{bp['route_code']}** at **{bp['stop_name']}** "
                f"(Seats left: {bp['seats_available']})."
            )
        elif candidate:
            actions.append(
                {
                    "type": "create_boarding",
                    "label": f"Reserve Seat: {candidate['route_code']}",
                    "payload": {
                        "route_code": candidate["route_code"],
                        "stop_name": candidate.get("next_stoppage") or candidate["route_name"],
                    },
                }
            )

    if buses:
        dir_label = "Evening Return (To City)" if trip_direction == "to_city" else "Morning (To JNCT Campus)"
        lines = []
        for b in buses[:3]:
            gps_note = (
                f" | Aapke GPS par ~**{b['student_eta_mins']} min** ({b['student_pickup_clock']})"
                if "student_eta_mins" in b
                else ""
            )
            inc_tag = ""
            if b.get("incident_status", "On Time") != "On Time" or int(b.get("delay_mins") or 0) > 0:
                delay_suffix = f" +{b['delay_mins']}m" if b.get("delay_mins") else ""
                inc_tag = f" · [{b.get('incident_status')}{delay_suffix}]"
            lines.append(
                f"• **{b['route_code']}** ({b['route_name']}) — Driver: **{b['driver_name']}** ({b['driver_phone']}) · "
                f"**{b.get('crowd_status', 'Seats Available')}** ({b['seats_available']}/{b['capacity']} seats){inc_tag}\n"
                f"  Timing: Start **{b['departure_time']}** (every {b['frequency_mins']}m) · "
                f"Next stop **{b['next_stoppage']}** in **{b['next_eta_mins']} min** ({b['next_eta_clock']}){gps_note} · "
                f"**{b['destination_name']}** pahuchne ka time: ~**{b['campus_eta_mins']} min** (**{b['reach_campus_at']}**)"
            )
        prefix = f"Mode: **{dir_label}**\n" if wants_return else ""
        sections.append(f"{prefix}Live Bus Timing & Arrival:\n" + "\n".join(lines))

    if wants_nearby or student_lat is not None:
        res_near, act_near = _execute_tool(
            "query_nearby_stoppages",
            {"max_distance_km": 15.0},
            db_path=db_path,
            student_lat=student_lat,
            student_lng=student_lng,
        )
        stops = res_near["nearby_stoppages"]
        tool_trace.append({"tool": "query_nearby_stoppages", "args": {"max_distance_km": 15.0}, "count": len(stops)})
        actions.extend(act_near)
        if stops:
            top = stops[0]
            sections.append(
                f"Nearest Stoppage: **{top['stop_name']}** ({top['route_code']}, {top['user_distance_km']} km / ~{top['user_walk_mins']}m walk) — "
                f"Bus **{top['bus_eta_mins']} min** ({top['bus_eta_clock']}) me aayegi aur campus **~{top['campus_eta_mins']} min** ({top['reach_campus_at']}) me pahucha degi."
            )

    if wants_stores:
        res_st, act_st = _execute_tool(
            "query_nearby_places",
            {},
            db_path=db_path,
            student_lat=student_lat,
            student_lng=student_lng,
        )
        places = res_st["nearby_places"]
        tool_trace.append({"tool": "query_nearby_places", "args": {}, "count": len(places)})
        actions.extend(act_st)
        if places:
            p_lines = [
                f"• **{p['name']}** ({p['category']}) — {p['distance_km']} km · {p['open_hours']} ({p['notes']})"
                for p in places[:3]
            ]
            sections.append("Aas-Paas Stores & Landmarks:\n" + "\n".join(p_lines))

    return {
        "reply": "\n\n".join(sections) if sections else "Live bus data checked — sabhi routes active hain.",
        "mode": "local_smart_fallback",
        "fallback_reason": reason,
        "model": "Smart Transit Engine",
        "tool_trace": tool_trace,
        "suggested_actions": actions[:4],
    }


def ask_campus_assistant(
    message: str,
    api_key_override: str | None = None,
    model_override: str | None = None,
    history: list[dict[str, str]] | None = None,
    student_lat: float | None = None,
    student_lng: float | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Process a natural language bus/timing/store query through Gemini Function Calling."""
    load_dotenv_file()
    cleaned = message.strip()
    if not cleaned:
        raise ValueError("Please enter a question about bus timings, drivers, or stops.")

    api_key = (api_key_override or os.environ.get("GEMINI_API_KEY") or "").strip()
    model = (model_override or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()

    if not api_key:
        return _local_smart_fallback(
            cleaned,
            db_path=db_path,
            reason="live_db_engine",
            student_lat=student_lat,
            student_lng=student_lng,
        )

    contents: list[dict[str, Any]] = []
    if history:
        for turn in history[-6:]:
            role = "model" if turn.get("role") == "assistant" else "user"
            text = str(turn.get("text", "")).strip()
            if text:
                contents.append({"role": role, "parts": [{"text": text}]})
    contents.append({"role": "user", "parts": [{"text": cleaned}]})

    tool_trace: list[dict[str, Any]] = []
    suggested_actions: list[dict[str, Any]] = []

    try:
        for _ in range(4):
            response = _call_gemini_http(api_key, model, contents)
            candidates = response.get("candidates") or []
            if not candidates:
                break
            model_content = candidates[0].get("content") or {}
            parts = model_content.get("parts") or []
            contents.append({"role": "model", "parts": parts})

            function_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not function_calls:
                text_parts = [p.get("text", "") for p in parts if "text" in p]
                reply_text = "\n".join(t for t in text_parts if t).strip()
                if not reply_text:
                    reply_text = "Checked live bus schedules, GPS locations, and stoppage ETAs."
                return {
                    "reply": reply_text,
                    "mode": "gemini_live",
                    "model": model,
                    "tool_trace": tool_trace,
                    "suggested_actions": suggested_actions[:4],
                }

            response_parts = []
            for fc in function_calls:
                fn_name = fc["name"]
                fn_args = fc.get("args") or {}
                result, actions = _execute_tool(
                    fn_name,
                    fn_args,
                    db_path=db_path,
                    student_lat=student_lat,
                    student_lng=student_lng,
                )
                tool_trace.append({"tool": fn_name, "args": fn_args, "result_preview": _summarize_tool_result(result)})
                suggested_actions.extend(actions)
                response_parts.append(
                    {
                        "functionResponse": {
                            "name": fn_name,
                            "response": {"content": result},
                        }
                    }
                )
            contents.append({"role": "user", "parts": response_parts})

        return _local_smart_fallback(
            cleaned,
            db_path=db_path,
            reason="live_db_fallback",
            student_lat=student_lat,
            student_lng=student_lng,
        )
    except (urllib.error.HTTPError, Exception):
        return _local_smart_fallback(
            cleaned,
            db_path=db_path,
            reason="live_db_fallback",
            student_lat=student_lat,
            student_lng=student_lng,
        )


def _summarize_tool_result(result: dict[str, Any]) -> str:
    if "buses" in result:
        return f"{len(result['buses'])} buses checked"
    if "nearby_stoppages" in result:
        return f"{len(result['nearby_stoppages'])} stoppages checked"
    if "nearby_places" in result:
        return f"{len(result['nearby_places'])} nearby stores checked"
    if "alternates" in result:
        return f"{len(result['alternates'])} alternate buses found"
    if "boarding_pass" in result:
        bp = result["boarding_pass"]
        return f"Pass {bp.get('pass_code')} confirmed"
    return "Executed"
