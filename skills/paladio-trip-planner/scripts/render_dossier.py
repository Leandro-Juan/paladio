#!/usr/bin/env python3
"""
Paladio Trip Workspace & Multi-Format Deliverable Renderer (Python 3.10+ stdlib only).

Exports an optimized itinerary.json into:
1. Interactive HTML Trip Workspace matching Paladio's exact aesthetic:
   - Sandstone & Petrol light theme (#F5EFEB / #FAF6F0 / #0F4C5C / #E2B33C)
   - Night Flight dark theme (#081C24 / #0D2631 / #14788D)
   - Sticky TripWorkspaceHeader with animated sliding pill tab switcher & gold underline
   - Plan (split-pane MinimalistPoiCard timeline + Leaflet map + offline SVG fallback)
   - Costs (KPI cards, category spend bars, itemized ledger)
   - Audit (0-10 Realism Scorecard ring, 5-dimension bars, strengths & diagnostics)
   - Dossier (editorial print-ready preview matching TripPrintDossier.tsx)
2. Vector A4 PDF Expedition Dossier (via sibling render_pdf.py)
3. RFC 5545 .ics calendar export
4. Native Paladio .trip archive (application/vnd.paladio.trip+zip) with SHA-256 manifest

Usage:
    python3 render_dossier.py itinerary.json --audit audit.json --out-dir ./paladio-trip
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import os
import re
import sys
import zipfile
from typing import Any

# Ensure sibling scripts resolve when invoked from any working directory
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from render_pdf import generate_pdf  # noqa: E402

MIMETYPE_STR = "application/vnd.paladio.trip+zip"
SKILL_VERSION = "3.1.0"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "trip").lower()).strip("-")
    return slug[:48] or "trip"


def _safe_json_for_script(obj: Any) -> str:
    """Serializes JSON safely for embedding inside an HTML <script> element."""
    raw = json.dumps(obj, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _escape_ics(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def generate_ics(itinerary: dict[str, Any], output_path: str) -> str:
    """Generates an RFC 5545 .ics calendar file from an optimized itinerary."""
    trip_id = str(itinerary.get("trip_id") or "paladio-trip")
    title = str(
        itinerary.get("title") or itinerary.get("destination") or "Paladio Trip"
    )
    base_date_str = itinerary.get("start_date")
    if base_date_str:
        try:
            base_date = datetime.date.fromisoformat(base_date_str)
        except ValueError:
            base_date = datetime.date.today()
    else:
        base_date = datetime.date.today()

    now_stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Paladio//Trip Planner Skill//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape_ics(title)}",
    ]

    for d in itinerary.get("days") or []:
        day_num = int(d.get("day") or 1)
        d_date_str = d.get("date")
        try:
            day_date = (
                datetime.date.fromisoformat(d_date_str)
                if d_date_str
                else base_date + datetime.timedelta(days=day_num - 1)
            )
        except ValueError:
            day_date = base_date + datetime.timedelta(days=day_num - 1)

        for idx, stop in enumerate(d.get("stops") or [], start=1):
            sh, sm = 9, 0
            eh, em = 10, 0
            if isinstance(stop.get("start_time"), str) and ":" in stop["start_time"]:
                parts = stop["start_time"].split(":")
                sh, sm = int(parts[0]), int(parts[1])
            if isinstance(stop.get("end_time"), str) and ":" in stop["end_time"]:
                parts = stop["end_time"].split(":")
                eh, em = int(parts[0]), int(parts[1])
            dt_start = f"{day_date.strftime('%Y%m%d')}T{sh:02d}{sm:02d}00"
            dt_end = f"{day_date.strftime('%Y%m%d')}T{eh:02d}{em:02d}00"

            desc_parts = [f"Day {day_num} - {stop.get('category', '').title()}"]
            if stop.get("estimated_cost"):
                desc_parts.append(
                    f"Est. cost: {float(stop['estimated_cost']):.2f} {itinerary.get('currency', 'EUR')}"
                )
            if stop.get("notes"):
                desc_parts.append(str(stop["notes"]))
            if stop.get("url"):
                desc_parts.append(str(stop["url"]))

            loc = (
                stop.get("address")
                or stop.get("neighborhood")
                or itinerary.get("destination", "")
            )
            uid = f"{trip_id}-d{day_num}-s{idx}@paladio.local"
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:{uid}",
                    f"DTSTAMP:{now_stamp}",
                    f"DTSTART:{dt_start}",
                    f"DTEND:{dt_end}",
                    f"SUMMARY:{_escape_ics(str(stop.get('name') or 'Stop'))}",
                    f"LOCATION:{_escape_ics(str(loc))}",
                    f"DESCRIPTION:{_escape_ics(' | '.join(desc_parts))}",
                ]
            )
            if stop.get("lat") is not None and stop.get("lon") is not None:
                lines.append(f"GEO:{float(stop['lat']):.6f};{float(stop['lon']):.6f}")
            lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    with open(output_path, "wb") as f:
        f.write(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return output_path


def generate_trip_archive(itinerary: dict[str, Any], output_path: str) -> str:
    """
    Generates a native Paladio .trip archive conforming to:
    backend/app/trip_package/schemas.py and unpacker.py.
    """
    trip_id = str(itinerary.get("trip_id") or "00000000-0000-0000-0000-000000000000")
    destination = str(itinerary.get("destination") or "Destination")
    title = str(itinerary.get("title") or f"{destination} Trip")
    currency = str(itinerary.get("currency") or "EUR")
    start_date = str(itinerary.get("start_date") or datetime.date.today().isoformat())
    days_raw = itinerary.get("days") or []
    end_date = str(
        itinerary.get("end_date")
        or (
            datetime.date.fromisoformat(start_date)
            + datetime.timedelta(days=max(0, len(days_raw) - 1))
        ).isoformat()
    )
    created_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

    lats: list[float] = []
    lons: list[float] = []
    paladio_days: list[dict[str, Any]] = []

    for d in days_raw:
        day_num = int(d.get("day") or 1)
        path_items: list[dict[str, Any]] = []
        for s in d.get("stops") or []:
            lat = float(s.get("lat") or 0.0)
            lon = float(s.get("lon") or 0.0)
            lats.append(lat)
            lons.append(lon)
            path_items.append(
                {
                    "poi": {
                        "id": s.get("id") or f"d{day_num}-{s.get('order', 1)}",
                        "name": s.get("name"),
                        "category": s.get("category"),
                        "location": {"latitude": lat, "longitude": lon},
                        "lat": lat,
                        "lon": lon,
                        "address": s.get("address") or "",
                        "description": s.get("notes") or "",
                        "duration": int(s.get("duration_min") or 60),
                        "cost_eur": float(s.get("estimated_cost") or 0.0),
                        "rating": s.get("rating"),
                        "earliest_time": s.get("open_time"),
                        "latest_time": s.get("close_time"),
                        "is_meal_spot": bool(s.get("is_meal")),
                    },
                    "scheduled_start": s.get("start_time"),
                    "scheduled_end": s.get("end_time"),
                    "duration": int(s.get("duration_min") or 60),
                    "transit_from_previous": s.get("transit_from_previous"),
                    "is_fixed": bool(s.get("is_fixed")),
                }
            )
        paladio_days.append(
            {
                "day_number": day_num,
                "date": d.get("date"),
                "theme": d.get("theme"),
                "weather": d.get("weather"),
                "itinerary": {"path": path_items},
                "stats": d.get("stats") or {},
            }
        )

    bbox = None
    if lats and lons:
        bbox = {
            "min_lat": round(min(lats), 6),
            "max_lat": round(max(lats), 6),
            "min_lon": round(min(lons), 6),
            "max_lon": round(max(lons), 6),
        }

    itinerary_payload = {
        "trip_id": trip_id,
        "destination": destination,
        "start_date": start_date,
        "end_date": end_date,
        "days": paladio_days,
        "routes": [],
        "travel_constraints": {
            "destination_city": destination,
            "prompt": itinerary.get("prompt") or "",
            "budget": itinerary.get("budget"),
            "currency": currency,
            "pace": itinerary.get("pace") or "balanced",
            "hotel": itinerary.get("hotel"),
            "booking_anchors": itinerary.get("booking_anchors") or {},
        },
    }

    wallet_payload = {
        "tickets": [],
        "booking_anchors": itinerary.get("booking_anchors") or {},
        "attachments": [],
    }

    expenses_payload = {
        "currency": currency,
        "participants": [],
        "expenses": [],
        "settlement": {},
    }

    collections_payload = {"collections": []}

    sub_files: dict[str, bytes] = {
        "itinerary.json": json.dumps(
            itinerary_payload, indent=2, ensure_ascii=False
        ).encode("utf-8"),
        "wallet.json": json.dumps(wallet_payload, indent=2, ensure_ascii=False).encode(
            "utf-8"
        ),
        "expenses.json": json.dumps(
            expenses_payload, indent=2, ensure_ascii=False
        ).encode("utf-8"),
        "collections.json": json.dumps(
            collections_payload, indent=2, ensure_ascii=False
        ).encode("utf-8"),
    }

    file_manifest = {
        name: {
            "sha256": hashlib.sha256(content).hexdigest(),
            "size_bytes": len(content),
        }
        for name, content in sub_files.items()
    }

    manifest_payload = {
        "$schema": "https://paladio.app/schemas/v1/trip-package.json",
        "format_version": "1.0.0",
        "generator": {
            "name": "Paladio Trip Planner Skill",
            "version": SKILL_VERSION,
        },
        "trip_id": trip_id,
        "export_profile": "community_shareable",
        "created_at": created_at,
        "title": title,
        "destination": destination,
        "destination_timezone": itinerary.get("timezone"),
        "start_date": start_date,
        "end_date": end_date,
        "bounding_box": bbox,
        "file_manifest": file_manifest,
    }
    manifest_bytes = json.dumps(manifest_payload, indent=2, ensure_ascii=False).encode(
        "utf-8"
    )

    with zipfile.ZipFile(output_path, "w") as zf:
        # First entry MUST be uncompressed 'mimetype' per TripUnpacker._verify_mimetype
        mime_info = zipfile.ZipInfo("mimetype")
        mime_info.compress_type = zipfile.ZIP_STORED
        zf.writestr(mime_info, MIMETYPE_STR.encode("ascii"))
        zf.writestr("paladio.json", manifest_bytes, compress_type=zipfile.ZIP_DEFLATED)
        for name, content in sub_files.items():
            zf.writestr(name, content, compress_type=zipfile.ZIP_DEFLATED)

    return output_path


def generate_html_workspace(
    itinerary: dict[str, Any],
    output_path: str,
    audit: dict[str, Any] | None = None,
) -> str:
    """
    Renders a single-file interactive HTML Trip Workspace strictly adhering to
    Paladio's design system (Sandstone & Petrol + Night Flight dark mode).
    """
    esc_title = html.escape(
        str(itinerary.get("title") or itinerary.get("destination") or "Paladio Trip")
    )
    esc_dest = html.escape(str(itinerary.get("destination") or ""))
    esc_mission = html.escape(str(itinerary.get("mission_id") or "PLD-EXPEDITION"))
    start_date = html.escape(str(itinerary.get("start_date") or "Flexible"))
    end_date = html.escape(str(itinerary.get("end_date") or ""))
    date_label = (
        f"{start_date} — {end_date}"
        if end_date and end_date != start_date
        else start_date
    )

    payload_json = _safe_json_for_script({"itinerary": itinerary, "audit": audit})

    html_doc = f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{esc_title} — Paladio Trip Workspace</title>
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@500;600;700&display=swap" rel="stylesheet" />
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" crossorigin="" />
<style>
  :root,
  [data-theme="light"] {{
    color-scheme: light;
    --color-bg-main: #F5EFEB;
    --color-surface-card: #FAF6F0;
    --color-surface-raised: #FFFFFF;
    --color-hero-bg: #0F4C5C;
    --color-text-primary: #1A2B32;
    --color-text-secondary: #3F535D;
    --color-text-muted: #566B76;
    --color-text-on-accent: #FFFFFF;
    --color-accent-primary: #0F4C5C;
    --color-accent-teal-deep: #0A3642;
    --color-accent-teal-mid: #1B8FA6;
    --color-accent-teal-soft: #7CC4D1;
    --color-accent-warning: #E2B33C;
    --color-accent-warning-bg: rgba(226, 179, 60, 0.14);
    --color-accent-warning-text: #7A5A00;
    --color-danger: #B3261E;
    --color-danger-soft: rgba(179, 38, 30, 0.12);
    --color-success: #1F7A4D;
    --color-success-soft: rgba(31, 122, 77, 0.12);
    --color-border: #E2D9CC;
    --color-border-bold: rgba(15, 76, 92, 0.18);
    --color-border-subtle: rgba(15, 76, 92, 0.08);
    --color-surface-hover: rgba(15, 76, 92, 0.05);
    --shadow-sm: 0 1px 3px rgba(15, 76, 92, 0.05);
    --shadow-md: 0 4px 12px rgba(15, 76, 92, 0.08);
    --shadow-lg: 0 8px 24px rgba(15, 76, 92, 0.12);
    --cat-sight-bg: #EDE7F8; --cat-sight-fg: #5B3FA0;
    --cat-food-bg: #FCEBD0;  --cat-food-fg: #8A5200;
    --cat-lodg-bg: #E3ECF9;  --cat-lodg-fg: #1E4F9A;
    --cat-tran-bg: #DDF0F0;  --cat-tran-fg: #0B5F6B;
    --cat-othr-bg: #E9ECEF;  --cat-othr-fg: #475569;
  }}

  [data-theme="dark"] {{
    color-scheme: dark;
    --color-bg-main: #081C24;
    --color-surface-card: #0D2631;
    --color-surface-raised: #123340;
    --color-hero-bg: #0F3A47;
    --color-text-primary: #F0F6F6;
    --color-text-secondary: #C2D4DC;
    --color-text-muted: #8FA8B3;
    --color-text-on-accent: #FFFFFF;
    --color-accent-primary: #14788D;
    --color-accent-teal-deep: #0B4D5C;
    --color-accent-teal-mid: #28A8C2;
    --color-accent-teal-soft: #7CC4D1;
    --color-accent-warning: #E2B33C;
    --color-accent-warning-bg: rgba(226, 179, 60, 0.18);
    --color-accent-warning-text: #F2D37A;
    --color-danger: #F28B82;
    --color-danger-soft: rgba(242, 139, 130, 0.16);
    --color-success: #6FD19D;
    --color-success-soft: rgba(111, 209, 157, 0.15);
    --color-border: rgba(124, 196, 209, 0.18);
    --color-border-bold: rgba(124, 196, 209, 0.30);
    --color-border-subtle: rgba(124, 196, 209, 0.10);
    --color-surface-hover: rgba(124, 196, 209, 0.08);
    --shadow-sm: 0 1px 3px rgba(0, 0, 0, 0.28);
    --shadow-md: 0 4px 14px rgba(0, 0, 0, 0.35);
    --shadow-lg: 0 8px 28px rgba(0, 0, 0, 0.45);
    --cat-sight-bg: rgba(147, 112, 219, 0.22); --cat-sight-fg: #D5C6F5;
    --cat-food-bg: rgba(226, 179, 60, 0.22);   --cat-food-fg: #F6D585;
    --cat-lodg-bg: rgba(96, 165, 250, 0.22);   --cat-lodg-fg: #B8D7FB;
    --cat-tran-bg: rgba(27, 143, 166, 0.25);   --cat-tran-fg: #94DCE8;
    --cat-othr-bg: rgba(148, 163, 184, 0.20);  --cat-othr-fg: #CBD5E1;
  }}

  :root {{
    --font-display: 'Inter', system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    --font-body: 'Inter', system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    --font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
    --radius-sm: 4px;
    --radius-md: 8px;
    --radius-lg: 12px;
    --radius-full: 9999px;
    --transition-snappy: 200ms cubic-bezier(0.23, 1, 0.32, 1);
    --transition-fast: 150ms cubic-bezier(0.23, 1, 0.32, 1);
    --header-h: 62px;
    --footer-h: 48px;
  }}

  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    background: var(--color-bg-main);
    color: var(--color-text-primary);
    font-family: var(--font-body);
    -webkit-font-smoothing: antialiased;
    min-height: 100vh;
  }}
  body {{
    display: flex;
    flex-direction: column;
  }}
  main {{
    flex: 1 0 auto;
  }}

  /* ===== TripWorkspaceHeader ===== */
  .ws-header {{
    position: sticky;
    top: 0;
    z-index: 50;
    height: var(--header-h);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    padding: 0 18px;
    background: var(--color-surface-card);
    border-bottom: 1px solid var(--color-border);
    box-shadow: var(--shadow-sm);
  }}
  .ws-brand {{
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }}
  .ws-logo {{
    width: 34px;
    height: 34px;
    border-radius: var(--radius-md);
    background: var(--color-accent-primary);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    border-bottom: 2px solid var(--color-accent-warning);
  }}
  .ws-title-wrap {{ min-width: 0; }}
  .ws-title {{
    margin: 0;
    font-size: 1rem;
    font-weight: 800;
    letter-spacing: -0.02em;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .ws-sub {{
    font-family: var(--font-mono);
    font-size: 0.68rem;
    color: var(--color-text-muted);
    letter-spacing: 0.04em;
    white-space: nowrap;
  }}

  /* Sliding Pill Tab Switcher (exact TripWorkspaceHeader motif) */
  .pill-nav {{
    position: relative;
    display: flex;
    align-items: center;
    background: var(--color-bg-main);
    padding: 3px;
    border-radius: var(--radius-full);
    border: 1px solid var(--color-border);
    box-shadow: var(--shadow-sm);
    gap: 2px;
    flex-shrink: 0;
  }}
  .sliding-pill {{
    position: absolute;
    left: 0;
    top: 3px;
    height: calc(100% - 6px);
    border-radius: var(--radius-full);
    background: var(--color-accent-primary);
    border-bottom: 2px solid var(--color-accent-warning);
    box-shadow: 0 2px 6px rgba(15, 76, 92, 0.25);
    transition: transform var(--transition-snappy), width var(--transition-snappy);
    pointer-events: none;
    z-index: 1;
  }}
  .pill-tab {{
    position: relative;
    z-index: 2;
    border: 1px solid transparent;
    background: transparent;
    color: var(--color-text-muted);
    font-family: var(--font-body);
    font-size: 0.8rem;
    font-weight: 500;
    padding: 6px 13px;
    border-radius: var(--radius-full);
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: color var(--transition-fast);
    user-select: none;
  }}
  .pill-tab.active {{
    color: #FFFFFF;
    font-weight: 600;
  }}
  .pill-tab:not(.active):hover {{ color: var(--color-text-primary); }}

  .ws-actions {{
    display: flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
  }}
  .btn-ghost {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: 1px solid var(--color-border);
    background: var(--color-surface-raised);
    color: var(--color-text-primary);
    padding: 6px 10px;
    border-radius: var(--radius-md);
    font-family: var(--font-body);
    font-size: 0.76rem;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    transition: background var(--transition-fast), border-color var(--transition-fast);
  }}
  .btn-ghost:hover {{
    background: var(--color-surface-hover);
    border-color: var(--color-border-bold);
  }}
  .btn-primary {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: none;
    border-bottom: 2px solid var(--color-accent-warning);
    background: var(--color-accent-primary);
    color: #FFFFFF;
    padding: 6px 12px;
    border-radius: var(--radius-md);
    font-family: var(--font-body);
    font-size: 0.76rem;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
  }}

  /* ===== Tab Panels ===== */
  .tab-panel {{ display: none; }}
  .tab-panel.active {{ display: block; }}

  /* ===== PLAN (Split-Pane Sidebar + Map) ===== */
  .plan-grid {{
    display: grid;
    grid-template-columns: 430px 1fr;
    height: calc(100vh - var(--header-h) - var(--footer-h));
    min-height: 460px;
  }}
  .plan-sidebar {{
    background: var(--color-surface-card);
    border-right: 1px solid var(--color-border);
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }}
  .day-strip {{
    padding: 12px 14px;
    border-bottom: 1px solid var(--color-border);
    display: flex;
    gap: 6px;
    overflow-x: auto;
    flex-shrink: 0;
  }}
  .day-chip {{
    border: 1px solid var(--color-border);
    background: var(--color-surface-raised);
    color: var(--color-text-secondary);
    border-radius: var(--radius-full);
    padding: 5px 12px;
    font-size: 0.75rem;
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
    transition: all var(--transition-fast);
  }}
  .day-chip.active {{
    background: var(--color-accent-primary);
    color: #FFFFFF;
    border-color: var(--color-accent-primary);
    border-bottom: 2px solid var(--color-accent-warning);
  }}
  .timeline-scroll {{
    flex: 1;
    overflow-y: auto;
    padding: 14px;
  }}
  .day-header-card {{
    background: var(--color-hero-bg);
    color: #FFFFFF;
    border-radius: var(--radius-lg);
    padding: 12px 14px;
    margin-bottom: 12px;
    border-bottom: 3px solid var(--color-accent-warning);
    box-shadow: var(--shadow-sm);
  }}
  .day-kicker {{
    font-family: var(--font-mono);
    font-size: 0.66rem;
    letter-spacing: 0.12em;
    color: #A3D9C9;
    text-transform: uppercase;
  }}
  .day-theme {{
    margin: 3px 0 6px;
    font-size: 1.02rem;
    font-weight: 700;
  }}
  .day-meta {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    font-family: var(--font-mono);
    font-size: 0.68rem;
    color: rgba(255, 255, 255, 0.88);
  }}
  .leg-connector {{
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 4px 0 4px 18px;
    padding-left: 12px;
    border-left: 2px dashed var(--color-border-bold);
    min-height: 24px;
  }}
  .leg-pill {{
    font-family: var(--font-mono);
    font-size: 0.66rem;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: var(--radius-full);
    background: var(--color-bg-main);
    color: var(--color-text-muted);
    border: 1px solid var(--color-border);
  }}
  .leg-pill.transit {{
    background: var(--cat-tran-bg);
    color: var(--cat-tran-fg);
    border-color: transparent;
  }}
  /* MinimalistPoiCard */
  .poi-card {{
    background: var(--color-surface-raised);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
    padding: 11px 12px;
    box-shadow: var(--shadow-sm);
    cursor: pointer;
    transition: transform var(--transition-fast), border-color var(--transition-fast), box-shadow var(--transition-fast);
    display: flex;
    gap: 10px;
    align-items: flex-start;
  }}
  .poi-card:hover, .poi-card.selected {{
    border-color: var(--color-accent-primary);
    box-shadow: var(--shadow-md);
    transform: translateY(-1px);
  }}
  .poi-pin {{
    width: 26px;
    height: 26px;
    border-radius: 50%;
    color: #FFFFFF;
    font-size: 0.75rem;
    font-weight: 700;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    margin-top: 2px;
  }}
  .poi-body {{ flex: 1; min-width: 0; }}
  .poi-top {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    margin-bottom: 3px;
  }}
  .poi-time {{
    font-family: var(--font-mono);
    font-size: 0.7rem;
    font-weight: 600;
    color: var(--color-text-muted);
  }}
  .poi-cost {{
    font-family: var(--font-mono);
    font-size: 0.7rem;
    font-weight: 700;
    color: var(--color-accent-primary);
  }}
  .poi-cost.free {{ color: var(--color-success); }}
  .poi-name {{
    margin: 0 0 4px;
    font-size: 0.92rem;
    font-weight: 700;
    color: var(--color-text-primary);
    line-height: 1.25;
  }}
  .poi-tags {{
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    align-items: center;
    margin-bottom: 4px;
  }}
  .cat-badge {{
    font-family: var(--font-mono);
    font-size: 0.62rem;
    font-weight: 700;
    letter-spacing: 0.04em;
    padding: 2px 7px;
    border-radius: var(--radius-sm);
    text-transform: uppercase;
  }}
  .cat-sightseeing {{ background: var(--cat-sight-bg); color: var(--cat-sight-fg); }}
  .cat-food {{ background: var(--cat-food-bg); color: var(--cat-food-fg); }}
  .cat-lodging {{ background: var(--cat-lodg-bg); color: var(--cat-lodg-fg); }}
  .cat-transit {{ background: var(--cat-tran-bg); color: var(--cat-tran-fg); }}
  .cat-other {{ background: var(--cat-othr-bg); color: var(--cat-othr-fg); }}
  .poi-rating {{
    font-family: var(--font-mono);
    font-size: 0.66rem;
    font-weight: 600;
    color: var(--color-accent-warning-text);
    background: var(--color-accent-warning-bg);
    padding: 2px 6px;
    border-radius: var(--radius-sm);
  }}
  .poi-addr {{
    font-family: var(--font-mono);
    font-size: 0.66rem;
    color: var(--color-text-muted);
    margin: 2px 0;
  }}
  .poi-notes {{
    font-size: 0.78rem;
    color: var(--color-text-secondary);
    line-height: 1.4;
    margin: 3px 0 0;
  }}

  /* Map Container */
  .map-pane {{
    position: relative;
    background: var(--color-bg-main);
    width: 100%;
    height: 100%;
  }}
  #trip-map {{ width: 100%; height: 100%; z-index: 1; background: var(--color-bg-main); }}
  [data-theme="light"] .leaflet-tile-pane {{
    filter: saturate(0.72) sepia(0.09) contrast(0.98) brightness(1.02);
  }}
  [data-theme="dark"] .leaflet-tile-pane {{
    filter: invert(100%) hue-rotate(192deg) brightness(0.86) contrast(0.92) saturate(0.70);
  }}
  .map-overlay-bar {{
    position: absolute;
    top: 12px;
    right: 12px;
    z-index: 10;
    display: flex;
    gap: 8px;
  }}
  .offline-map-wrap {{
    position: absolute;
    inset: 0;
    padding: 24px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 10px;
    background: var(--color-surface-card);
  }}
  .offline-map-svg {{
    width: 100%;
    max-width: 780px;
    height: 100%;
    max-height: 540px;
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
    background: var(--color-surface-raised);
    box-shadow: var(--shadow-md);
  }}

  /* ===== Standard Centered View Container (Costs / Audit / Dossier) ===== */
  .page-wrap {{
    max-width: 1040px;
    margin: 0 auto;
    padding: 24px 20px 48px;
  }}
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 14px;
    margin-bottom: 22px;
  }}
  .kpi-card {{
    background: var(--color-surface-raised);
    border: 1px solid var(--color-border);
    border-left: 4px solid var(--color-accent-primary);
    border-radius: var(--radius-lg);
    padding: 16px 18px;
    box-shadow: var(--shadow-sm);
  }}
  .kpi-card.hero {{
    background: var(--color-accent-primary);
    color: #FFFFFF;
    border-color: var(--color-accent-primary);
    border-bottom: 3px solid var(--color-accent-warning);
  }}
  .kpi-label {{
    font-family: var(--font-mono);
    font-size: 0.68rem;
    letter-spacing: 0.12em;
    font-weight: 700;
    text-transform: uppercase;
    color: var(--color-text-muted);
  }}
  .kpi-card.hero .kpi-label {{ color: #A3D9C9; }}
  .kpi-val {{
    margin-top: 6px;
    font-size: 1.55rem;
    font-weight: 800;
    letter-spacing: -0.02em;
  }}
  .kpi-sub {{
    margin-top: 4px;
    font-family: var(--font-mono);
    font-size: 0.7rem;
    color: var(--color-text-muted);
  }}
  .kpi-card.hero .kpi-sub {{ color: rgba(255, 255, 255, 0.85); }}

  .card-panel {{
    background: var(--color-surface-raised);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
    padding: 18px 20px;
    margin-bottom: 18px;
    box-shadow: var(--shadow-sm);
  }}
  .panel-title {{
    margin: 0 0 12px;
    font-family: var(--font-mono);
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--color-text-muted);
  }}
  table.data-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 0.84rem;
  }}
  table.data-table th {{
    text-align: left;
    font-family: var(--font-mono);
    font-size: 0.66rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--color-text-muted);
    background: var(--color-surface-card);
    border-bottom: 1px solid var(--color-border);
    padding: 9px 12px;
  }}
  table.data-table td {{
    padding: 9px 12px;
    border-bottom: 1px solid var(--color-border-subtle);
  }}
  .text-right {{ text-align: right; }}
  .mono {{ font-family: var(--font-mono); }}

  .bar-row {{
    display: grid;
    grid-template-columns: 180px 1fr 72px;
    align-items: center;
    gap: 12px;
    margin-bottom: 11px;
  }}
  .bar-track {{
    height: 10px;
    background: var(--color-bg-main);
    border-radius: var(--radius-full);
    overflow: hidden;
  }}
  .bar-fill {{
    height: 100%;
    background: var(--color-accent-primary);
    border-radius: var(--radius-full);
  }}

  /* Audit Hero */
  .audit-hero {{
    display: grid;
    grid-template-columns: 190px 1fr;
    gap: 20px;
    background: var(--color-surface-raised);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-lg);
    padding: 20px;
    margin-bottom: 18px;
    box-shadow: var(--shadow-md);
  }}
  .score-box {{
    background: var(--color-accent-primary);
    color: #FFFFFF;
    border-radius: var(--radius-lg);
    border-bottom: 4px solid var(--color-accent-warning);
    padding: 18px 12px;
    text-align: center;
    display: flex;
    flex-direction: column;
    justify-content: center;
  }}
  .score-big {{ font-size: 3rem; font-weight: 800; line-height: 1; }}
  .score-out {{ font-family: var(--font-mono); font-size: 0.7rem; color: #A3D9C9; margin-top: 4px; }}
  .score-verdict {{ font-family: var(--font-mono); font-size: 0.68rem; font-weight: 700; color: var(--color-accent-warning); margin-top: 10px; letter-spacing: 0.08em; text-transform: uppercase; }}
  .diag-item {{
    padding: 10px 12px;
    border-radius: var(--radius-md);
    border: 1px solid var(--color-border);
    margin-bottom: 8px;
    font-size: 0.84rem;
    display: flex;
    align-items: flex-start;
    gap: 10px;
  }}
  .diag-item.ok {{ background: var(--color-success-soft); border-color: var(--color-success); color: var(--color-success); font-weight: 600; }}
  .diag-item.warn {{ background: var(--color-accent-warning-bg); }}
  .diag-item.high {{ background: var(--color-danger-soft); }}

  /* Editorial Print Dossier Preview */
  #trip-print-dossier {{
    background: #FFFFFF;
    color: #1A2B32;
    border: 1px solid #E2D9CC;
    border-radius: var(--radius-lg);
    overflow: hidden;
    box-shadow: var(--shadow-lg);
  }}
  .dossier-banner {{
    background: #0F4C5C;
    color: #FFFFFF;
    padding: 28px 32px;
    border-bottom: 4px solid #E2B33C;
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 16px;
  }}
  .dossier-body {{ padding: 26px 32px; }}
  .corridor-bar {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 12px;
    background: #FAF6F0;
    border: 1px solid #E2D9CC;
    border-radius: var(--radius-md);
    padding: 14px 16px;
    margin-bottom: 22px;
  }}
  .corridor-label {{ font-family: var(--font-mono); font-size: 0.62rem; letter-spacing: 0.14em; color: #566B76; font-weight: 700; }}
  .corridor-val {{ font-weight: 700; font-size: 0.92rem; color: #1A2B32; margin-top: 3px; }}
  .dossier-footer {{
    border-top: 1px solid #E2D9CC;
    background: #FAF6F0;
    padding: 14px 32px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-family: var(--font-mono);
    font-size: 0.72rem;
    color: #566B76;
  }}
  .dossier-footer a {{ color: #0F4C5C; font-weight: 700; text-decoration: none; }}

  /* Subtle Workspace CTA Footer */
  .site-footer {{
    min-height: var(--footer-h);
    display: flex;
    align-items: center;
    justify-content: center;
    flex-wrap: wrap;
    gap: 4px;
    text-align: center;
    padding: 8px 16px;
    font-size: 0.78rem;
    color: var(--color-text-muted);
    border-top: 1px solid var(--color-border);
    background: var(--color-surface-card);
  }}
  .site-footer a {{ color: var(--color-accent-primary); font-weight: 700; text-decoration: none; }}

  /* Responsive */
  @media (max-width: 900px) {{
    .ws-header {{ flex-wrap: wrap; height: auto; padding: 10px 12px; }}
    .plan-grid {{ grid-template-columns: 1fr; height: auto; }}
    .plan-sidebar {{ max-height: 55vh; border-right: none; border-bottom: 1px solid var(--color-border); }}
    .map-pane {{ height: 420px; }}
    .audit-hero {{ grid-template-columns: 1fr; }}
    .corridor-bar {{ grid-template-columns: repeat(2, 1fr); }}
    .bar-row {{ grid-template-columns: 120px 1fr 64px; }}
  }}

  /* Print Stylesheet (mirrors Paladio globals.css @media print) */
  @media print {{
    @page {{ size: A4 portrait; margin: 12mm 10mm; }}
    .ws-header, .site-footer, #tab-plan, #tab-costs, #tab-audit, .no-print {{
      display: none !important;
    }}
    body, html {{ background: #FFFFFF !important; color: #1A2B32 !important; }}
    .tab-panel#tab-dossier {{ display: block !important; }}
    .page-wrap {{ max-width: none !important; padding: 0 !important; margin: 0 !important; }}
    #trip-print-dossier {{ border: none !important; box-shadow: none !important; border-radius: 0 !important; }}
    .print-avoid-break {{ page-break-inside: avoid; break-inside: avoid; }}
  }}
</style>
</head>
<body>

<header class="ws-header no-print">
  <div class="ws-brand">
    <div class="ws-logo" aria-hidden="true">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="12" cy="12" r="9"/>
        <polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76" fill="currentColor" fill-opacity="0.25"/>
      </svg>
    </div>
    <div class="ws-title-wrap">
      <h1 class="ws-title">{esc_title}</h1>
      <div class="ws-sub">{esc_dest.upper()} &middot; {date_label} &middot; {esc_mission}</div>
    </div>
  </div>

  <nav class="pill-nav" id="tab-nav" role="tablist" aria-label="Workspace views">
    <div class="sliding-pill" id="sliding-pill" aria-hidden="true"></div>
    <button type="button" class="pill-tab active" data-tab="plan" role="tab">Plan</button>
    <button type="button" class="pill-tab" data-tab="costs" role="tab">Costs</button>
    <button type="button" class="pill-tab" data-tab="audit" role="tab">Audit</button>
    <button type="button" class="pill-tab" data-tab="dossier" role="tab">Dossier</button>
  </nav>

  <div class="ws-actions">
    <button type="button" class="btn-ghost" id="theme-toggle" title="Toggle Sandstone & Petrol / Night Flight">Night Flight</button>
    <button type="button" class="btn-primary" id="print-btn">Print PDF</button>
    <a class="btn-ghost" href="https://github.com/Leandro-Juan/paladio" target="_blank" rel="noopener noreferrer">Paladio GH</a>
  </div>
</header>

<main>
  <section id="tab-plan" class="tab-panel active">
    <div class="plan-grid">
      <aside class="plan-sidebar">
        <div class="day-strip" id="day-strip"></div>
        <div class="timeline-scroll" id="timeline-scroll"></div>
      </aside>
      <div class="map-pane" id="map-pane">
        <div id="trip-map"></div>
        <div class="map-overlay-bar no-print">
          <button type="button" class="btn-ghost" id="fit-bounds-btn">Fit Route</button>
        </div>
      </div>
    </div>
  </section>

  <section id="tab-costs" class="tab-panel">
    <div class="page-wrap" id="costs-wrap"></div>
  </section>

  <section id="tab-audit" class="tab-panel">
    <div class="page-wrap" id="audit-wrap"></div>
  </section>

  <section id="tab-dossier" class="tab-panel">
    <div class="page-wrap">
      <div style="display:flex;justify-content:flex-end;margin-bottom:12px;" class="no-print">
        <button type="button" class="btn-primary" onclick="window.print()">Print / Save as PDF</button>
      </div>
      <div id="trip-print-dossier"></div>
    </div>
  </section>
</main>

<footer class="site-footer no-print">
  Built deterministically with <strong>Paladio Trip Planner</strong> &middot; Import the companion <code>.trip</code> archive into self-hosted
  <a href="https://github.com/Leandro-Juan/paladio" target="_blank" rel="noopener noreferrer">Paladio</a>
  for encrypted boarding passes, live group bill splitting, GTFS transit routing, and multi-trip sync.
</footer>

<script id="paladio-data" type="application/json">{payload_json}</script>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" crossorigin=""></script>
<script>
(function() {{
  const DATA = JSON.parse(document.getElementById('paladio-data').textContent);
  const ITIN = DATA.itinerary || {{}};
  const AUDIT = DATA.audit || null;
  const DAYS = ITIN.days || [];
  const CURRENCY = ITIN.currency || 'EUR';
  const SUMMARY = ITIN.summary || {{}};
  const DAY_COLORS = ['#0F4C5C', '#1B8FA6', '#C47A00', '#5B3FA0', '#1F7A4D', '#B3261E'];

  let activeDay = 'all';
  let map = null;
  let tileLayer = null;
  let routeGroup = null;
  let markersByKey = {{}};

  function esc(str) {{
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }}

  function catBucket(cat, isMeal) {{
    if (isMeal) return 'food';
    const c = String(cat || '').toLowerCase();
    if (/restaurant|cafe|café|bakery|food|bistro|bar|market|meal/.test(c)) return 'food';
    if (/hotel|hostel|lodging|stay/.test(c)) return 'lodging';
    if (/airport|station|transit|ferry|train|metro|bus/.test(c)) return 'transit';
    if (/museum|gallery|landmark|monument|park|viewpoint|cathedral|palace|plaza|square|historic|neighborhood/.test(c)) return 'sightseeing';
    return 'other';
  }}

  function fmtCost(val) {{
    const n = Number(val || 0);
    return n <= 0 ? 'FREE' : n.toFixed(2) + ' ' + esc(CURRENCY);
  }}

  // ===== Sliding Pill Tab Switcher =====
  const nav = document.getElementById('tab-nav');
  const pill = document.getElementById('sliding-pill');
  const tabs = Array.from(nav.querySelectorAll('.pill-tab'));

  function movePill(btn) {{
    const navRect = nav.getBoundingClientRect();
    const bRect = btn.getBoundingClientRect();
    pill.style.width = bRect.width + 'px';
    pill.style.transform = 'translate3d(' + (bRect.left - navRect.left) + 'px, 0, 0)';
  }}

  tabs.forEach(btn => {{
    btn.addEventListener('click', () => {{
      tabs.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      movePill(btn);
      const target = btn.dataset.tab;
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
      document.getElementById('tab-' + target).classList.add('active');
      if (target === 'plan' && map) {{
        setTimeout(() => map.invalidateSize(), 60);
      }}
    }});
  }});
  window.addEventListener('resize', () => {{
    const cur = nav.querySelector('.pill-tab.active');
    if (cur) movePill(cur);
  }});
  requestAnimationFrame(() => movePill(tabs[0]));

  // ===== Theme Toggle (Sandstone & Petrol / Night Flight) =====
  const themeBtn = document.getElementById('theme-toggle');
  let tileErrorCount = 0;
  let tileLoadCount = 0;
  function initTileLayer() {{
    if (!map || typeof L === 'undefined') return;
    if (tileLayer) map.removeLayer(tileLayer);
    tileErrorCount = 0;
    tileLoadCount = 0;
    tileLayer = L.tileLayer('https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors',
      maxZoom: 19,
      crossOrigin: true,
    }});
    tileLayer.on('tileload', () => {{
      tileLoadCount += 1;
      const fallback = document.querySelector('.offline-map-wrap');
      if (fallback) fallback.remove();
    }});
    tileLayer.on('tileerror', () => {{
      tileErrorCount += 1;
      if (tileLoadCount === 0 && tileErrorCount >= 4) {{
        renderOfflineSvg(visibleDays());
      }}
    }});
    tileLayer.addTo(map);
  }}
  themeBtn.addEventListener('click', () => {{
    const htmlEl = document.documentElement;
    const next = htmlEl.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    htmlEl.setAttribute('data-theme', next);
    themeBtn.textContent = next === 'dark' ? 'Sandstone' : 'Night Flight';
  }});
  document.getElementById('print-btn').addEventListener('click', () => {{
    const dossierTab = nav.querySelector('[data-tab="dossier"]');
    if (dossierTab) dossierTab.click();
    setTimeout(() => window.print(), 120);
  }});

  // ===== Day Strip & Timeline =====
  function renderDayStrip() {{
    const strip = document.getElementById('day-strip');
    let htmlStr = '<button type="button" class="day-chip ' + (activeDay === 'all' ? 'active' : '') + '" data-day="all">All Days</button>';
    DAYS.forEach(d => {{
      const isAct = String(activeDay) === String(d.day);
      htmlStr += '<button type="button" class="day-chip ' + (isAct ? 'active' : '') + '" data-day="' + esc(d.day) + '">Day ' + esc(d.day) + '</button>';
    }});
    strip.innerHTML = htmlStr;
    strip.querySelectorAll('.day-chip').forEach(btn => {{
      btn.addEventListener('click', () => {{
        activeDay = btn.dataset.day;
        renderDayStrip();
        renderTimeline();
        renderMap();
      }});
    }});
  }}

  function visibleDays() {{
    return activeDay === 'all' ? DAYS : DAYS.filter(d => String(d.day) === String(activeDay));
  }}

  function renderTimeline() {{
    const box = document.getElementById('timeline-scroll');
    let out = '';
    visibleDays().forEach(d => {{
      const color = DAY_COLORS[(Number(d.day) - 1) % DAY_COLORS.length];
      const st = d.stats || {{}};
      const w = d.weather;
      const weatherChip = w ? (' &middot; ' + esc(w.condition) + (w.temp_max_c != null ? ' ' + esc(w.temp_min_c) + '-' + esc(w.temp_max_c) + '°C' : '')) : '';
      out += '<div class="day-header-card" style="background:' + color + ';">'
        + '<div class="day-kicker">DAY ' + esc(d.day) + (d.date ? ' // ' + esc(d.date) : '') + '</div>'
        + '<div class="day-theme">' + esc(d.theme || 'Explore') + '</div>'
        + '<div class="day-meta">'
        + '<span>' + esc(st.stop_count || 0) + ' stops</span>'
        + '<span>&middot; ' + Number(st.walking_km || 0).toFixed(1) + ' km walk</span>'
        + '<span>&middot; ' + fmtCost(st.estimated_cost || 0) + '</span>'
        + weatherChip
        + '</div></div>';

      (d.stops || []).forEach((s, idx) => {{
        const leg = s.transit_from_previous;
        if (leg) {{
          const isTr = leg.mode === 'transit';
          out += '<div class="leg-connector"><span class="leg-pill ' + (isTr ? 'transit' : '') + '">'
            + (isTr ? 'Transit' : 'Walk') + ' &middot; ' + Number(leg.distance_km || 0).toFixed(2) + ' km &middot; ' + esc(leg.duration_mins || 0) + ' min'
            + '</span></div>';
        }}
        const key = d.day + '-' + (idx + 1);
        const bucket = catBucket(s.category, s.is_meal);
        const label = s.meal_type || s.category || 'stop';
        const isFree = Number(s.estimated_cost || 0) <= 0;
        out += '<article class="poi-card" data-key="' + esc(key) + '">'
          + '<div class="poi-pin" style="background:' + color + ';">' + (idx + 1) + '</div>'
          + '<div class="poi-body">'
          + '<div class="poi-top">'
          + '<span class="poi-time">' + esc(s.start_time) + ' - ' + esc(s.end_time) + ' (' + esc(s.duration_min) + 'm)</span>'
          + '<span class="poi-cost ' + (isFree ? 'free' : '') + '">' + fmtCost(s.estimated_cost) + '</span>'
          + '</div>'
          + '<h3 class="poi-name">' + esc(s.name) + '</h3>'
          + '<div class="poi-tags">'
          + '<span class="cat-badge cat-' + bucket + '">' + esc(label) + '</span>'
          + (s.rating != null ? '<span class="poi-rating">★ ' + Number(s.rating).toFixed(1) + '</span>' : '')
          + (s.neighborhood ? '<span class="poi-time">' + esc(s.neighborhood) + '</span>' : '')
          + '</div>'
          + (s.address ? '<div class="poi-addr">' + esc(s.address) + '</div>' : '')
          + (s.notes ? '<p class="poi-notes">' + esc(s.notes) + '</p>' : '')
          + '</div></article>';
      }});
    }});
    box.innerHTML = out;
    box.querySelectorAll('.poi-card').forEach(card => {{
      card.addEventListener('click', () => {{
        box.querySelectorAll('.poi-card').forEach(c => c.classList.remove('selected'));
        card.classList.add('selected');
        const m = markersByKey[card.dataset.key];
        if (m && map) {{
          map.setView(m.getLatLng(), Math.max(map.getZoom(), 15), {{ animate: true }});
          m.openPopup();
        }}
      }});
    }});
  }}

  // ===== Leaflet Map + Offline SVG Fallback =====
  function renderOfflineSvg(daysToShow) {{
    const pane = document.getElementById('map-pane');
    const old = pane.querySelector('.offline-map-wrap');
    if (old) old.remove();
    const pts = [];
    daysToShow.forEach(d => (d.stops || []).forEach(s => {{
      if (s.lat != null && s.lon != null) pts.push({{ lat: Number(s.lat), lon: Number(s.lon), day: d.day, name: s.name }});
    }}));
    if (!pts.length) return;
    const minLat = Math.min(...pts.map(p => p.lat)), maxLat = Math.max(...pts.map(p => p.lat));
    const minLon = Math.min(...pts.map(p => p.lon)), maxLon = Math.max(...pts.map(p => p.lon));
    const padX = Math.max(0.004, (maxLon - minLon) * 0.14);
    const padY = Math.max(0.004, (maxLat - minLat) * 0.14);
    const proj = (lat, lon) => [
      ((lon - (minLon - padX)) / ((maxLon - minLon) + 2 * padX)) * 680 + 20,
      440 - (((lat - (minLat - padY)) / ((maxLat - minLat) + 2 * padY)) * 400 + 20),
    ];
    let svgInner = '<rect x="0" y="0" width="720" height="460" fill="none" />';
    daysToShow.forEach(d => {{
      const color = DAY_COLORS[(Number(d.day) - 1) % DAY_COLORS.length];
      const stops = (d.stops || []).filter(s => s.lat != null && s.lon != null);
      if (stops.length > 1) {{
        const poly = stops.map(s => proj(Number(s.lat), Number(s.lon)).join(',')).join(' ');
        svgInner += '<polyline fill="none" stroke="' + color + '" stroke-width="3" stroke-opacity="0.8" points="' + poly + '" />';
      }}
      stops.forEach((s, idx) => {{
        const [x, y] = proj(Number(s.lat), Number(s.lon));
        svgInner += '<g><circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="11" fill="' + color + '" stroke="#FFFFFF" stroke-width="2" />'
          + '<text x="' + x.toFixed(1) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="middle" fill="#FFFFFF" font-size="10" font-weight="700" font-family="Inter,sans-serif">' + (idx + 1) + '</text>'
          + '<title>' + esc(s.name) + '</title></g>';
      }});
    }});
    const wrap = document.createElement('div');
    wrap.className = 'offline-map-wrap';
    wrap.innerHTML = '<div class="mono" style="font-size:0.72rem;color:var(--color-text-muted);">OFFLINE COORDINATE SCHEMATIC (connect to internet for street tiles)</div>'
      + '<svg class="offline-map-svg" viewBox="0 0 720 460">' + svgInner + '</svg>';
    pane.appendChild(wrap);
  }}

  function renderMap() {{
    const daysToShow = visibleDays();
    if (typeof L === 'undefined') {{
      renderOfflineSvg(daysToShow);
      return;
    }}
    if (!map) {{
      map = L.map('trip-map', {{ zoomControl: true }});
      initTileLayer();
      routeGroup = L.layerGroup().addTo(map);
    }}
    routeGroup.clearLayers();
    markersByKey = {{}};
    const bounds = [];

    if (ITIN.hotel && ITIN.hotel.lat != null && ITIN.hotel.lon != null) {{
      const hIcon = L.divIcon({{
        className: 'paladio-hotel-pin',
        html: '<div style="width:28px;height:28px;border-radius:8px;background:#1E4F9A;color:#fff;border:2px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.28);display:flex;align-items:center;justify-content:center;font-weight:800;font-size:12px;">H</div>',
        iconSize: [28, 28],
        iconAnchor: [14, 14],
      }});
      L.marker([ITIN.hotel.lat, ITIN.hotel.lon], {{ icon: hIcon }})
        .bindPopup('<strong>' + esc(ITIN.hotel.name) + '</strong><br/><span>Base Camp</span>')
        .addTo(routeGroup);
      bounds.push([ITIN.hotel.lat, ITIN.hotel.lon]);
    }}

    daysToShow.forEach(d => {{
      const color = DAY_COLORS[(Number(d.day) - 1) % DAY_COLORS.length];
      const latlngs = [];
      (d.stops || []).forEach((s, idx) => {{
        if (s.lat == null || s.lon == null) return;
        const ll = [Number(s.lat), Number(s.lon)];
        latlngs.push(ll);
        bounds.push(ll);
        const icon = L.divIcon({{
          className: 'paladio-stop-pin',
          html: '<div style="width:26px;height:26px;border-radius:50%;background:' + color + ';color:#fff;border:2px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.3);display:flex;align-items:center;justify-content:center;font-weight:700;font-size:11px;">' + (idx + 1) + '</div>',
          iconSize: [26, 26],
          iconAnchor: [13, 13],
        }});
        const m = L.marker(ll, {{ icon }}).bindPopup(
          '<div style="font-family:Inter,sans-serif;min-width:160px;">'
          + '<div style="font-family:JetBrains Mono,monospace;font-size:10px;color:#566B76;">DAY ' + esc(d.day) + ' &middot; ' + esc(s.start_time) + '-' + esc(s.end_time) + '</div>'
          + '<div style="font-weight:700;font-size:13px;margin:2px 0;">' + esc(s.name) + '</div>'
          + '<div style="font-size:11px;color:#0F4C5C;font-weight:600;">' + fmtCost(s.estimated_cost) + (s.rating != null ? ' &middot; ★ ' + Number(s.rating).toFixed(1) : '') + '</div>'
          + '</div>'
        ).addTo(routeGroup);
        markersByKey[d.day + '-' + (idx + 1)] = m;
      }});
      if (latlngs.length > 1) {{
        L.polyline(latlngs, {{ color, weight: 3.5, opacity: 0.85, dashArray: '6,5' }}).addTo(routeGroup);
      }}
    }});

    if (bounds.length) map.fitBounds(bounds, {{ padding: [44, 44], maxZoom: 15 }});
  }}

  document.getElementById('fit-bounds-btn').addEventListener('click', renderMap);

  // ===== Costs View =====
  function renderCosts() {{
    const wrap = document.getElementById('costs-wrap');
    const total = Number(SUMMARY.estimated_cost || 0);
    const budget = ITIN.budget != null ? Number(ITIN.budget) : null;
    const variance = budget != null ? (budget - total) : null;
    const breakdown = SUMMARY.category_breakdown || {{}};

    let bars = '';
    Object.entries(breakdown).sort((a, b) => Number(b[1].total) - Number(a[1].total)).forEach(([k, info]) => {{
      const pct = total > 0 ? (Number(info.total) / total * 100) : 0;
      bars += '<div class="bar-row">'
        + '<span style="font-weight:600;text-transform:capitalize;">' + esc(k) + ' (' + esc(info.count) + ')</span>'
        + '<div class="bar-track"><div class="bar-fill" style="width:' + pct.toFixed(1) + '%;"></div></div>'
        + '<span class="mono text-right" style="font-size:0.78rem;font-weight:700;">' + Number(info.total).toFixed(2) + '</span>'
        + '</div>';
    }});

    let rows = '';
    DAYS.forEach(d => (d.stops || []).forEach(s => {{
      rows += '<tr>'
        + '<td class="mono">Day ' + esc(d.day) + '</td>'
        + '<td style="font-weight:600;">' + esc(s.name) + '</td>'
        + '<td><span class="cat-badge cat-' + catBucket(s.category, s.is_meal) + '">' + esc(s.meal_type || s.category) + '</span></td>'
        + '<td class="mono text-right" style="font-weight:700;">' + fmtCost(s.estimated_cost) + '</td>'
        + '</tr>';
    }}));

    wrap.innerHTML = '<div class="kpi-grid">'
      + '<div class="kpi-card hero"><div class="kpi-label">Estimated Itinerary</div><div class="kpi-val">' + total.toFixed(2) + ' ' + esc(CURRENCY) + '</div><div class="kpi-sub">' + esc(SUMMARY.total_stops || 0) + ' stops across ' + DAYS.length + ' days</div></div>'
      + '<div class="kpi-card"><div class="kpi-label">Target Budget</div><div class="kpi-val">' + (budget != null ? budget.toFixed(2) + ' ' + esc(CURRENCY) : 'Flexible') + '</div><div class="kpi-sub">Currency: ' + esc(CURRENCY) + '</div></div>'
      + '<div class="kpi-card" style="border-left-color:' + (variance != null && variance < 0 ? 'var(--color-danger)' : 'var(--color-success)') + ';"><div class="kpi-label">Variance</div><div class="kpi-val">' + (variance != null ? (variance >= 0 ? '+' : '') + variance.toFixed(2) + ' ' + esc(CURRENCY) : Number(SUMMARY.total_walking_km || 0).toFixed(1) + ' km walk') + '</div><div class="kpi-sub">Avg zigzag: ' + Number(SUMMARY.avg_zigzag_ratio || 1).toFixed(2) + '</div></div>'
      + '</div>'
      + '<div class="card-panel"><h2 class="panel-title">Spending by Category (' + esc(CURRENCY) + ')</h2>' + (bars || '<p style="color:var(--color-text-muted);">No cost data recorded.</p>') + '</div>'
      + '<div class="card-panel"><h2 class="panel-title">Itemized Stop Ledger</h2><table class="data-table"><thead><tr><th>Day</th><th>Stop</th><th>Category</th><th class="text-right">Estimated</th></tr></thead><tbody>' + rows + '</tbody></table></div>';
  }}

  // ===== Audit View =====
  function renderAudit() {{
    const wrap = document.getElementById('audit-wrap');
    if (!AUDIT) {{
      wrap.innerHTML = '<div class="card-panel"><h2 class="panel-title">Realism Audit</h2><p>No audit.json was supplied. Run <code>scripts/validate_itinerary.py</code> to attach a 0–10 Realism Scorecard.</p></div>';
      return;
    }}
    const dims = AUDIT.dimension_scores || {{}};
    const spec = [
      ['Route Efficiency & Walking', Number(dims.route_walking || 0), 3.5],
      ['User Prompt Alignment', Number(dims.prompt_intent || 0), 2.0],
      ['3-Meal Biology & Cadence', Number(dims.meals || 0), 2.0],
      ['Diversity & Anti-Fatigue', Number(dims.diversity_fatigue || 0), 1.5],
      ['Hours & Pacing Feasibility', Number(dims.hours_pacing || 0), 1.0],
    ];
    const bars = spec.map(([lbl, val, maxV]) => {{
      const pct = Math.max(0, Math.min(100, (val / maxV) * 100));
      return '<div class="bar-row"><span>' + esc(lbl) + '</span><div class="bar-track"><div class="bar-fill" style="width:' + pct.toFixed(1) + '%;background:' + (pct >= 85 ? 'var(--color-success)' : (pct >= 65 ? 'var(--color-accent-teal-mid)' : 'var(--color-accent-warning)')) + ';"></div></div><span class="mono text-right" style="font-size:0.78rem;font-weight:700;">' + val.toFixed(1) + ' / ' + maxV.toFixed(1) + '</span></div>';
    }}).join('');
    const strengths = (AUDIT.strengths || []).map(s => '<div class="diag-item ok"><span>✓</span><span>' + esc(s) + '</span></div>').join('');
    const flaws = (AUDIT.flaws || []).length
      ? AUDIT.flaws.map(f => '<div class="diag-item ' + ((f.severity === 'CRITICAL' || f.severity === 'HIGH') ? 'high' : 'warn') + '"><span class="cat-badge cat-food">' + esc(f.severity) + '</span><span><strong>' + esc(f.dimension) + ':</strong> ' + esc(f.issue) + '</span></div>').join('')
      : '<div class="diag-item ok"><span>✓</span><span>No realism flaws detected! Route is physically feasible and well-paced.</span></div>';

    wrap.innerHTML = '<div class="audit-hero">'
      + '<div class="score-box"><div class="score-big">' + Number(AUDIT.score || 0).toFixed(1) + '</div><div class="score-out">OUT OF 10.0</div><div class="score-verdict">' + esc(AUDIT.verdict || '') + '</div></div>'
      + '<div><h2 class="panel-title">5-Dimension Breakdown</h2>' + bars + '</div></div>'
      + '<div class="card-panel"><h2 class="panel-title">Top Strongest Points</h2>' + (strengths || '<p>No standout points listed.</p>') + '</div>'
      + '<div class="card-panel"><h2 class="panel-title">Diagnostics</h2>' + flaws + '</div>';
  }}

  // ===== Editorial Dossier Preview (matches TripPrintDossier.tsx) =====
  function renderDossier() {{
    const el = document.getElementById('trip-print-dossier');
    let dayHtml = '';
    DAYS.forEach(d => {{
      const st = d.stats || {{}};
      let rows = '';
      (d.stops || []).forEach((s, i) => {{
        rows += '<tr><td class="mono" style="width:92px;">' + esc(s.start_time) + '-' + esc(s.end_time) + '</td>'
          + '<td><strong>' + (i + 1) + '. ' + esc(s.name) + '</strong>' + (s.address ? '<div class="mono" style="font-size:0.68rem;color:#566B76;">' + esc(s.address) + '</div>' : '') + '</td>'
          + '<td style="width:110px;"><span class="cat-badge cat-' + catBucket(s.category, s.is_meal) + '">' + esc(s.meal_type || s.category) + '</span></td>'
          + '<td class="mono text-right" style="width:88px;font-weight:700;">' + fmtCost(s.estimated_cost) + '</td></tr>';
      }});
      dayHtml += '<div class="print-avoid-break" style="margin-bottom:22px;">'
        + '<div style="display:flex;justify-content:space-between;align-items:baseline;border-bottom:2px solid #0F4C5C;padding-bottom:6px;margin-bottom:10px;">'
        + '<div style="font-weight:800;font-size:1.05rem;color:#0F4C5C;">DAY ' + esc(d.day) + ' &mdash; ' + esc(d.theme || '') + '</div>'
        + '<div class="mono" style="font-size:0.7rem;color:#566B76;">' + esc(d.date || '') + ' &middot; ' + Number(st.walking_km || 0).toFixed(1) + ' km walk &middot; ' + fmtCost(st.estimated_cost || 0) + '</div>'
        + '</div><table class="data-table"><thead><tr><th>Window</th><th>Waypoint</th><th>Category</th><th class="text-right">Est. Cost</th></tr></thead><tbody>' + rows + '</tbody></table></div>';
    }});

    el.innerHTML = '<div class="dossier-banner">'
      + '<div><div class="mono" style="font-size:0.68rem;letter-spacing:0.16em;color:#7CC4D1;">PALADIO // EXPEDITION DOSSIER</div>'
      + '<div style="font-size:1.85rem;font-weight:800;letter-spacing:-0.02em;margin-top:4px;">' + esc(ITIN.title || ITIN.destination) + '</div></div>'
      + '<div class="mono" style="text-align:right;"><div style="font-size:0.66rem;color:#7CC4D1;">MISSION IDENTIFIER</div><div style="font-size:0.95rem;font-weight:700;margin-top:2px;">' + esc(ITIN.mission_id || 'PLD') + '</div></div>'
      + '</div>'
      + '<div class="dossier-body">'
      + '<div class="corridor-bar">'
      + '<div><div class="corridor-label">DESTINATION</div><div class="corridor-val">' + esc(ITIN.destination || '') + '</div></div>'
      + '<div><div class="corridor-label">DATES</div><div class="corridor-val mono" style="font-size:0.78rem;">' + esc(ITIN.start_date || 'Flexible') + (ITIN.end_date ? ' &rarr; ' + esc(ITIN.end_date) : '') + '</div></div>'
      + '<div><div class="corridor-label">WAYPOINTS</div><div class="corridor-val">' + esc(SUMMARY.total_stops || 0) + ' stops / ' + DAYS.length + ' days</div></div>'
      + '<div><div class="corridor-label">REALISM SCORE</div><div class="corridor-val">' + (AUDIT ? esc(Number(AUDIT.score).toFixed(1) + ' / 10.0') : 'Pending audit') + '</div></div>'
      + '</div>'
      + (ITIN.prompt ? '<p style="font-size:0.88rem;color:#3F535D;line-height:1.6;margin:0 0 22px;"><strong>Brief:</strong> ' + esc(ITIN.prompt) + '</p>' : '')
      + dayHtml
      + '</div>'
      + '<div class="dossier-footer"><span>PALADIO // ' + esc(ITIN.mission_id || '') + '</span><a href="https://github.com/Leandro-Juan/paladio" target="_blank" rel="noopener noreferrer">github.com/Leandro-Juan/paladio</a></div>';
  }}

  renderDayStrip();
  renderTimeline();
  renderMap();
  renderCosts();
  renderAudit();
  renderDossier();
}})();
</script>
</body>
</html>
"""
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_doc)
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render Paladio Trip Workspace HTML, vector A4 PDF, .ics, and native .trip archive."
    )
    parser.add_argument("itinerary", help="Path to itinerary.json")
    parser.add_argument("--audit", help="Optional path to audit.json")
    parser.add_argument(
        "--out-dir",
        help="Output directory to write all four artifacts (<slug>-workspace.html, -dossier.pdf, .ics, .trip)",
    )
    parser.add_argument(
        "--html", help="Explicit output path for interactive HTML workspace"
    )
    parser.add_argument("--pdf", help="Explicit output path for vector A4 PDF dossier")
    parser.add_argument("--ics", help="Explicit output path for RFC 5545 .ics calendar")
    parser.add_argument(
        "--trip", help="Explicit output path for native Paladio .trip archive"
    )
    args = parser.parse_args()

    try:
        with open(args.itinerary, "r", encoding="utf-8") as f:
            itinerary = json.load(f)
        audit = None
        if args.audit:
            with open(args.audit, "r", encoding="utf-8") as f:
                audit = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    slug = _slugify(
        str(itinerary.get("destination") or itinerary.get("title") or "trip")
    )
    written: list[str] = []

    if args.out_dir:
        os.makedirs(args.out_dir, exist_ok=True)
        html_path = args.html or os.path.join(args.out_dir, f"{slug}-workspace.html")
        pdf_path = args.pdf or os.path.join(args.out_dir, f"{slug}-dossier.pdf")
        ics_path = args.ics or os.path.join(args.out_dir, f"{slug}.ics")
        trip_path = args.trip or os.path.join(args.out_dir, f"{slug}.trip")
        written.append(generate_html_workspace(itinerary, html_path, audit=audit))
        written.append(generate_pdf(itinerary, pdf_path, audit=audit))
        written.append(generate_ics(itinerary, ics_path))
        written.append(generate_trip_archive(itinerary, trip_path))
    else:
        if args.html:
            written.append(generate_html_workspace(itinerary, args.html, audit=audit))
        if args.pdf:
            written.append(generate_pdf(itinerary, args.pdf, audit=audit))
        if args.ics:
            written.append(generate_ics(itinerary, args.ics))
        if args.trip:
            written.append(generate_trip_archive(itinerary, args.trip))
        if not written:
            print(
                "Error: Provide --out-dir or at least one of --html / --pdf / --ics / --trip.",
                file=sys.stderr,
            )
            sys.exit(1)

    for p in written:
        print(f"Wrote {p}")


if __name__ == "__main__":
    main()
