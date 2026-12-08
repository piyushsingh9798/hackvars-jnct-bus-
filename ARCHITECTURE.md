# Smart Campus OS — Hackathon PS 1 Architecture

## Problem Statement (PS 1)
> **Smart Campus**: Build a tool that solves a real campus problem, like finding library seats or reducing canteen queues.
> **Gemini**: Understands student queries in natural language and suggests answers.

## Solution: **CampusPulse AI**
A unified, real-time Smart Campus platform backed by SQLite telemetry and powered by **Google Gemini API (Function Calling + Grounded Campus Context)**.

### Core Modules
1. **Gemini Natural Language Campus Copilot (`gemini_service.py`)**
   - Understands student queries in natural English or Hinglish (e.g., *"Quiet seat with charger near CS block and fastest canteen option?"*).
   - Uses **Gemini Function Calling** (`query_library_seats`, `query_canteen_queues`, `query_campus_buses`, `query_free_rooms`, `reserve_library_seat`, `create_canteen_order`) to inspect live database state before answering.
   - Returns natural language guidance + structured action cards + transparent tool-call reasoning trace for hackathon judges.
   - Includes a deterministic smart intent-routing fallback when `GEMINI_API_KEY` is not yet provided so the demo never breaks.

2. **Library Seat Finder (`db.py` + Library View)**
   - Multi-floor seat inventory (Floor 1 Collaborative, Floor 2 Quiet Study, Floor 3 Research & Tech Pods).
   - Attributes: `has_power`, `zone_type`, `has_monitor`, `status` (`available`, `occupied`, `reserved`), `reserved_by`.
   - Instant seat check-in / reservation / release with live occupancy metrics.

3. **Canteen Smart Queue & Pre-Order (`db.py` + Canteen View)**
   - Multiple counters (Main Thali Express, Quick Bites & Rolls, Chai & Coffee Bar, Fresh Juice & Bowls).
   - Live queue count, average prep time per order, calculated wait time (`queue_count * avg_prep_mins / active_staff`), and crowd level (`Low`, `Moderate`, `High`).
   - Virtual Token Pre-Ordering: students reserve a pickup token remotely instead of waiting in physical lines.

4. **Campus Shuttle & Free Classrooms (`db.py` + Mobility View)**
   - Real-time campus bus routes, next departure ETA, seats left, and status.
   - Vacant classroom / lab finder by building and capacity.

5. **Hackathon Judge / Demo Simulator**
   - One-click scenario presets (`Normal Campus Day`, `Lunch Rush Hour`, `Finals Exam Week`) to demonstrate how live telemetry changes and how Gemini dynamically adapts its recommendations.
