# JNCT Bus Live — Smart Campus Transit & Gemini AI (Hackathon PS 1)

**Problem Statement 1 (Smart Campus)**:
> *Build a tool that solves a real campus problem... Gemini: Understands student queries in natural language and suggests answers.*

---

## Core Features
1. **Google-Maps-Style Live Road Map (Leaflet + OSRM)**
   - Real Bhopal/JNCT road routing (`OSRM`), **Street Map & Satellite View** toggle, `Expand Map`, search bar, and pulsing blue Student GPS dot.
   - Smooth `requestAnimationFrame` bus glide with directional heading arrows (`▲`) and 3-second Live Sync.
2. **Driver Phone GPS Broadcast + Crowd Status**
   - Zero hardware cost: Driver opens the direct driver link (`/?tab=busmap&driver=JNCT-01`), taps **Start Driver GPS** (with Screen Wake Lock), and broadcasts live `lat, lng, speed, heading, accuracy`.
   - Live Crowd updates (`Seats Available`, `Filling Fast`, `Standing Only`, `Bus Full`).
3. **Cumulative Road-Order ETAs & Bus Arrival Alerts (`🔔`)**
   - Computes realistic cumulative route ETAs (`1.28x` road factor along ordered stops) with exact clock arrival times (`reach_campus_at`).
   - Students can set **Alert ≤ 4m** on any stoppage for a visual banner, browser notification, and audio chime.
4. **Nearby Stores & Landmarks**
   - Displays nearby stores, medical shops, food corners, and petrol pumps right on the map and in sorted cards.
5. **JNCT Bus Gemini AI + Voice Mic (`🎤`)**
   - Natural English & Hinglish queries via **Google Gemini Function Calling** (`query_campus_buses`, `query_nearby_stoppages`, `query_nearby_places`) + Web Speech voice input (`🎤`).
6. **Full Customization + Presenter PIN Lock (`1234`) + 1-Click Reset**
   - Add/Edit/Delete buses, schedules, drivers, stoppages (`Use My GPS` or `Pick on Map`), and nearby stores.
   - Lock public editing with PIN (`1234` default, configurable via `ADMIN_PIN` env var) before sharing on WhatsApp.

---

## Quick Start (Local)
```bash
cp .env.example .env
# Add your GEMINI_API_KEY in .env
python3 server.py
```
Open `http://127.0.0.1:8080`.

## Permanent 24/7 Free Cloud Deploy (Render)
1. Push this folder to a GitHub repository.
2. Go to [Render](https://render.com) → **New + → Blueprint** (or **Web Service**) and select your repo (`render.yaml` & `Procfile` are already configured!).
3. Add `GEMINI_API_KEY` (and optional `ADMIN_PIN`) in Render **Environment Variables**.
4. Deploy to get a permanent `https://<your-app>.onrender.com` link for WhatsApp & mobile GPS!

## Run Automated Tests
```bash
python3 -m unittest discover -s tests -v
```
