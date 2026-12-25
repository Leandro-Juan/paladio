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
import base64
import datetime
import hashlib
import html
import json
import os
import re
import sys
import urllib.parse
import zipfile
from typing import Any

# Ensure sibling scripts resolve when invoked from any working directory
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from render_pdf import generate_pdf  # noqa: E402

MIMETYPE_STR = "application/vnd.paladio.trip+zip"
SKILL_VERSION = "3.1.0"
DEFAULT_DEMO_BASE_URL = "https://paladio-xi.vercel.app/dashboard"


def build_demo_auto_import_url(
    trip_path: str, base_url: str = DEFAULT_DEMO_BASE_URL
) -> str:
    """Encodes a .trip archive into a one-click Paladio Demo auto-import URL."""
    with open(trip_path, "rb") as f:
        raw = f.read()
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    filename = urllib.parse.quote(os.path.basename(trip_path))
    return f"{base_url}#import_trip={encoded}&name={filename}"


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
        "title": title,
        "destination": destination,
        "start_date": start_date,
        "end_date": end_date,
        "hotel": itinerary.get("hotel"),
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


TEMPLATE_PATH = os.path.join(
    os.path.dirname(_SCRIPT_DIR), "assets", "workspace_template.html"
)


def generate_html_workspace(
    itinerary: dict[str, Any],
    output_path: str,
    audit: dict[str, Any] | None = None,
    demo_url: str = "https://paladio-xi.vercel.app",
) -> str:
    """
    Renders a single-file interactive HTML Trip Workspace by filling the
    standalone Paladio workspace template (assets/workspace_template.html).
    """
    if not os.path.isfile(TEMPLATE_PATH):
        raise FileNotFoundError(f"Workspace template not found at {TEMPLATE_PATH}.")

    with open(TEMPLATE_PATH, "r", encoding="utf-8") as f:
        template = f.read()

    esc_title = html.escape(
        str(itinerary.get("title") or itinerary.get("destination") or "Paladio Trip")
    )
    esc_dest = html.escape(str(itinerary.get("destination") or "Trip"))
    esc_mission = html.escape(str(itinerary.get("mission_id") or "PLD-EXPEDITION"))
    esc_demo_url = html.escape(demo_url, quote=True)
    start_date = html.escape(str(itinerary.get("start_date") or "Flexible"))
    end_date = html.escape(str(itinerary.get("end_date") or ""))
    date_label = (
        f"{start_date} — {end_date}"
        if end_date and end_date != start_date
        else start_date
    )

    payload_json = _safe_json_for_script({"itinerary": itinerary, "audit": audit})
    html_doc = (
        template.replace("__PALADIO_TITLE__", esc_title)
        .replace("__PALADIO_DESTINATION__", esc_dest)
        .replace("__PALADIO_DATE_RANGE__", date_label)
        .replace("__PALADIO_MISSION_ID__", esc_mission)
        .replace("__PALADIO_DEMO_URL__", esc_demo_url)
        .replace("__PALADIO_DATA_JSON__", payload_json)
    )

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
    parser.add_argument(
        "--demo-url-file",
        help="Optional output path to save the one-click Paladio Demo auto-import URL",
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
    written: list[tuple[str, str]] = []
    demo_url: str | None = None

    if args.out_dir:
        os.makedirs(args.out_dir, exist_ok=True)
        html_path = args.html or os.path.join(args.out_dir, f"{slug}-workspace.html")
        pdf_path = args.pdf or os.path.join(args.out_dir, f"{slug}-dossier.pdf")
        ics_path = args.ics or os.path.join(args.out_dir, f"{slug}.ics")
        trip_path = args.trip or os.path.join(args.out_dir, f"{slug}.trip")
        demo_url_path = args.demo_url_file or os.path.join(
            args.out_dir, f"{slug}-demo-url.txt"
        )
        # Build .trip first so HTML header Live Demo button embeds the auto-import link
        written.append(("TRIP", generate_trip_archive(itinerary, trip_path)))
        demo_url = build_demo_auto_import_url(trip_path)
        with open(demo_url_path, "w", encoding="utf-8") as f:
            f.write(demo_url + "\n")
        written.append(("DEMO_URL_FILE", demo_url_path))
        written.append(
            (
                "HTML",
                generate_html_workspace(
                    itinerary, html_path, audit=audit, demo_url=demo_url
                ),
            )
        )
        written.append(("PDF", generate_pdf(itinerary, pdf_path, audit=audit)))
        written.append(("ICS", generate_ics(itinerary, ics_path)))
    else:
        if args.trip:
            written.append(("TRIP", generate_trip_archive(itinerary, args.trip)))
            demo_url = build_demo_auto_import_url(args.trip)
            if args.demo_url_file:
                with open(args.demo_url_file, "w", encoding="utf-8") as f:
                    f.write(demo_url + "\n")
                written.append(("DEMO_URL_FILE", args.demo_url_file))
        if args.html:
            written.append(
                (
                    "HTML",
                    generate_html_workspace(
                        itinerary,
                        args.html,
                        audit=audit,
                        demo_url=demo_url or "https://paladio-xi.vercel.app",
                    ),
                )
            )
        if args.pdf:
            written.append(("PDF", generate_pdf(itinerary, args.pdf, audit=audit)))
        if args.ics:
            written.append(("ICS", generate_ics(itinerary, args.ics)))
        if not written:
            print(
                "Error: Provide --out-dir or at least one of --html / --pdf / --ics / --trip.",
                file=sys.stderr,
            )
            sys.exit(1)

    for label, path in written:
        print(f"{label}: {path}")
    if demo_url:
        print(f"DEMO_URL: {demo_url}")


if __name__ == "__main__":
    main()
