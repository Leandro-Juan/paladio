"""End-to-end tests for the standalone Paladio Trip Planner skill and packager."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "paladio-trip-planner"
SCRIPTS_DIR = SKILL_DIR / "scripts"
PACKAGER = REPO_ROOT / "scripts" / "package_skill.py"


def _sample_candidates() -> dict[str, Any]:
    """Synthetic 2-day test fixture (strictly scoped to automated tests)."""
    return {
        "title": "Test City Cultural Weekend",
        "destination": "Paris",
        "start_date": "2027-05-10",
        "days": 2,
        "budget": 350.0,
        "currency": "EUR",
        "pace": "packed",
        "prompt": "First-time visit with iconic highlights, museums, and local cafés",
        "timezone": "Europe/Paris",
        "hotel": {
            "name": "Hôtel Saint-Germain Test",
            "lat": 48.8555,
            "lon": 2.3335,
            "address": "12 Rue de Seine, Paris",
        },
        "weather_forecast": [
            {
                "date": "2027-05-10",
                "condition": "Sunny",
                "temp_min_c": 14,
                "temp_max_c": 22,
                "precip_prob": 10,
            },
            {
                "date": "2027-05-11",
                "condition": "Light Rain",
                "temp_min_c": 12,
                "temp_max_c": 17,
                "precip_prob": 80,
            },
        ],
        "candidates": [
            # Day-area cluster A (outdoor-heavy)
            {
                "name": "Jardin du Luxembourg",
                "lat": 48.8462,
                "lon": 2.3372,
                "category": "park",
                "duration_min": 60,
                "estimated_cost": 0.0,
                "rating": 4.8,
                "open_time": "08:00",
                "close_time": "20:00",
                "indoor": False,
                "must_see": True,
                "neighborhood": "Saint-Germain",
                "address": "Paris 6e",
                "notes": "Morning stroll through classic gardens.",
            },
            {
                "name": "Pont Neuf & Île de la Cité",
                "lat": 48.8566,
                "lon": 2.3412,
                "category": "viewpoint",
                "duration_min": 45,
                "estimated_cost": 0.0,
                "rating": 4.7,
                "open_time": "00:00",
                "close_time": "23:59",
                "indoor": False,
                "must_see": True,
                "neighborhood": "Île de la Cité",
                "address": "Pont Neuf",
                "notes": "Riverfront landmark viewpoint.",
            },
            {
                "name": "Place des Vosges",
                "lat": 48.8556,
                "lon": 2.3655,
                "category": "square",
                "duration_min": 40,
                "estimated_cost": 0.0,
                "rating": 4.7,
                "open_time": "00:00",
                "close_time": "23:59",
                "indoor": False,
                "neighborhood": "Le Marais",
                "address": "Place des Vosges",
                "notes": "Historic arcade square.",
            },
            {
                "name": "Musée Carnavalet",
                "lat": 48.8573,
                "lon": 2.3622,
                "category": "museum",
                "duration_min": 95,
                "estimated_cost": 0.0,
                "rating": 4.6,
                "open_time": "10:00",
                "close_time": "18:00",
                "indoor": True,
                "heavy_indoor": True,
                "neighborhood": "Le Marais",
                "address": "23 Rue de Sévigné",
                "notes": "Free permanent history exhibition.",
            },
            # Day-area cluster B (indoor-heavy, should pair with rainy Day 2)
            {
                "name": "Musée d'Orsay",
                "lat": 48.8600,
                "lon": 2.3266,
                "category": "museum",
                "duration_min": 110,
                "estimated_cost": 16.0,
                "rating": 4.9,
                "open_time": "09:30",
                "close_time": "18:00",
                "indoor": True,
                "heavy_indoor": True,
                "must_see": True,
                "neighborhood": "Rive Gauche",
                "address": "1 Rue de la Légion d'Honneur",
                "notes": "Impressionist masterpieces in a former station.",
            },
            {
                "name": "Musée de l'Orangerie",
                "lat": 48.8638,
                "lon": 2.3226,
                "category": "museum",
                "duration_min": 80,
                "estimated_cost": 12.5,
                "rating": 4.7,
                "open_time": "09:00",
                "close_time": "18:00",
                "indoor": True,
                "heavy_indoor": True,
                "neighborhood": "Tuileries",
                "address": "Jardin des Tuileries",
                "notes": "Monet's Water Lilies oval galleries.",
            },
            {
                "name": "Jardin des Tuileries",
                "lat": 48.8635,
                "lon": 2.3275,
                "category": "park",
                "duration_min": 40,
                "estimated_cost": 0.0,
                "rating": 4.6,
                "open_time": "07:00",
                "close_time": "21:00",
                "indoor": False,
                "neighborhood": "Tuileries",
                "address": "Place de la Concorde",
                "notes": "Buffer walk between galleries.",
            },
            {
                "name": "Passage des Panoramas",
                "lat": 48.8712,
                "lon": 2.3418,
                "category": "covered market",
                "duration_min": 45,
                "estimated_cost": 0.0,
                "rating": 4.5,
                "open_time": "08:00",
                "close_time": "22:00",
                "indoor": True,
                "neighborhood": "Grands Boulevards",
                "address": "11 Boulevard Montmartre",
                "notes": "Covered 19th-century arcade ideal for rain.",
            },
            # Expensive optional stop that should be filtered when budget is tight
            {
                "name": "Private Yacht Dinner Gala",
                "lat": 48.8640,
                "lon": 2.2950,
                "category": "landmark",
                "duration_min": 120,
                "estimated_cost": 500.0,
                "rating": 4.2,
                "indoor": True,
                "neighborhood": "Champ de Mars",
                "notes": "Over-budget luxury attraction.",
            },
            # 6 grounded meal candidates (2 breakfast, 2 lunch, 2 dinner)
            {
                "name": "Café de Flore",
                "lat": 48.8540,
                "lon": 2.3326,
                "category": "cafe",
                "meal_type": "breakfast",
                "duration_min": 45,
                "estimated_cost": 16.0,
                "rating": 4.4,
                "neighborhood": "Saint-Germain",
                "address": "172 Bd Saint-Germain",
                "notes": "Classic morning espresso & croissant.",
            },
            {
                "name": "Boulangerie Poilâne",
                "lat": 48.8513,
                "lon": 2.3277,
                "category": "bakery",
                "meal_type": "breakfast",
                "duration_min": 35,
                "estimated_cost": 10.0,
                "rating": 4.7,
                "neighborhood": "Saint-Germain",
                "address": "8 Rue du Cherche-Midi",
                "notes": "Renowned sourdough bakery.",
            },
            {
                "name": "Bistro Paul Bert Test",
                "lat": 48.8565,
                "lon": 2.3560,
                "category": "bistro",
                "meal_type": "lunch",
                "duration_min": 60,
                "estimated_cost": 28.0,
                "rating": 4.6,
                "neighborhood": "Le Marais",
                "address": "Rue Vieille du Temple",
                "notes": "Midday lunch break.",
            },
            {
                "name": "Café Marly Test",
                "lat": 48.8618,
                "lon": 2.3350,
                "category": "bistro",
                "meal_type": "lunch",
                "duration_min": 60,
                "estimated_cost": 26.0,
                "rating": 4.5,
                "neighborhood": "Louvre",
                "address": "93 Rue de Rivoli",
                "notes": "Sheltered arcade lunch.",
            },
            {
                "name": "Chez Fernand Test",
                "lat": 48.8548,
                "lon": 2.3390,
                "category": "restaurant",
                "meal_type": "dinner",
                "duration_min": 75,
                "estimated_cost": 42.0,
                "rating": 4.7,
                "neighborhood": "Saint-Germain",
                "address": "Rue Guisarde",
                "notes": "Evening dining.",
            },
            {
                "name": "L'As du Dinner Test",
                "lat": 48.8576,
                "lon": 2.3591,
                "category": "restaurant",
                "meal_type": "dinner",
                "duration_min": 75,
                "estimated_cost": 38.0,
                "rating": 4.6,
                "neighborhood": "Le Marais",
                "address": "Rue des Rosiers",
                "notes": "Relaxed dinner spot.",
            },
        ],
    }


def _run_script(script_name: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_optimizer_validator_and_determinism(tmp_path: Path) -> None:
    cand_path = tmp_path / "candidates.json"
    out_a = tmp_path / "itinerary_a.json"
    out_b = tmp_path / "itinerary_b.json"
    cand_path.write_text(json.dumps(_sample_candidates()), encoding="utf-8")

    res_a = _run_script("optimize_trip.py", [str(cand_path), "-o", str(out_a)])
    res_b = _run_script("optimize_trip.py", [str(cand_path), "-o", str(out_b)])
    assert res_a.returncode == 0, res_a.stderr
    assert res_b.returncode == 0, res_b.stderr
    assert out_a.read_text(encoding="utf-8") == out_b.read_text(encoding="utf-8")

    itin = json.loads(out_a.read_text(encoding="utf-8"))
    assert itin["summary"]["estimated_cost"] <= 350.0
    assert any(
        o["name"] == "Private Yacht Dinner Gala" and o["reason"] == "budget_cap"
        for o in itin["omitted_candidates"]
    )

    # Rainy day (Day 2) should receive the more indoor-heavy cluster
    day1_indoor = sum(
        1 for s in itin["days"][0]["stops"] if not s["is_meal"] and s["indoor"]
    )
    day2_indoor = sum(
        1 for s in itin["days"][1]["stops"] if not s["is_meal"] and s["indoor"]
    )
    assert day2_indoor >= day1_indoor

    for day in itin["days"]:
        assert day["stats"]["meal_count"] == 3
        assert day["stats"]["heavy_indoor_count"] <= 2
        stops = day["stops"]
        for i in range(len(stops) - 1):
            assert not (stops[i]["heavy_indoor"] and stops[i + 1]["heavy_indoor"])

    # Run realism validator
    audit_res = _run_script("validate_itinerary.py", [str(out_a), "--json"])
    assert audit_res.returncode == 0, audit_res.stderr
    audit = json.loads(audit_res.stdout)
    assert audit["score"] >= 8.5, audit
    assert not [f for f in audit["flaws"] if f["severity"] in ("CRITICAL", "HIGH")]


def test_optimizer_fails_fast_on_missing_coordinates(tmp_path: Path) -> None:
    bad = {"destination": "Rome", "days": 1, "candidates": [{"name": "No Coords"}]}
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps(bad), encoding="utf-8")
    res = _run_script(
        "optimize_trip.py", [str(bad_path), "-o", str(tmp_path / "out.json")]
    )
    assert res.returncode == 1
    assert "lat" in res.stderr.lower()


def test_render_html_pdf_ics_and_trip_roundtrip(tmp_path: Path) -> None:
    data = _sample_candidates()
    # Inject XSS payload into notes to verify safe HTML escaping
    data["candidates"][0]["notes"] = '<script>alert("xss")</script> Garden notes'
    cand_path = tmp_path / "candidates.json"
    itin_path = tmp_path / "itinerary.json"
    audit_path = tmp_path / "audit.json"
    out_dir = tmp_path / "deliverables"
    cand_path.write_text(json.dumps(data), encoding="utf-8")

    assert (
        _run_script(
            "optimize_trip.py", [str(cand_path), "-o", str(itin_path)]
        ).returncode
        == 0
    )
    val = _run_script("validate_itinerary.py", [str(itin_path), "--json"])
    assert val.returncode == 0, val.stderr
    audit_path.write_text(val.stdout, encoding="utf-8")

    rend = _run_script(
        "render_dossier.py",
        [str(itin_path), "--audit", str(audit_path), "--out-dir", str(out_dir)],
    )
    assert rend.returncode == 0, rend.stderr

    html_file = out_dir / "paris-workspace.html"
    pdf_file = out_dir / "paris-dossier.pdf"
    ics_file = out_dir / "paris.ics"
    trip_file = out_dir / "paris.trip"
    demo_url_file = out_dir / "paris-demo-url.txt"
    for f in (html_file, pdf_file, ics_file, trip_file, demo_url_file):
        assert f.is_file() and f.stat().st_size > 200

    # Verify auto-import Demo URL decodes to exact .trip archive bytes
    demo_url = demo_url_file.read_text(encoding="utf-8").strip()
    assert demo_url.startswith("https://paladio-xi.vercel.app/dashboard#import_trip=")
    assert f"DEMO_URL: {demo_url}" in rend.stdout
    fragment = urllib.parse.parse_qs(urllib.parse.urlparse(demo_url).fragment)
    encoded_b64 = fragment["import_trip"][0]
    padded_b64 = encoded_b64 + "=" * ((4 - len(encoded_b64) % 4) % 4)
    assert base64.urlsafe_b64decode(padded_b64) == trip_file.read_bytes()
    assert fragment["name"][0] == "paris.trip"

    # HTML checks: authentic Paladio template tokens, OpenFreeMap MapLibre vector map, streamlined UI, auto-import demo URL, XSS safety
    html_text = html_file.read_text(encoding="utf-8")
    for token in (
        "#F5EFEB",
        "#0F4C5C",
        "#E2B33C",
        "sliding-pill",
        "floating-sidebar",
        "border-radius: 9999px",
        "paladio-hull",
        "Math.cos",
        "offline-map-svg",
        "@media print",
        "maplibre-gl",
        "tiles.openfreemap.org/styles/liberty",
        "attributionControl: false",
        "map.flyTo({ center:",
        "paladio-xi.vercel.app",
        "dashboard#import_trip=",
    ):
        assert token in html_text, f"Missing expected token: {token}"
    for forbidden in (
        "leaflet",
        "cartocdn.com",
        "el.style.position = 'relative'",
        "chaikinSmooth",
        "theme-toggle",
        'data-tab="audit"',
        'data-tab="dossier"',
        "search-toggle",
        "weather-toggle",
        "legs-toggle",
        "__PALADIO_",
        '<script>alert("xss")</script>',
    ):
        assert forbidden not in html_text, f"Unexpected forbidden token: {forbidden}"
    assert "\\u003cscript\\u003e" in html_text

    # PDF checks: valid header, EOF, catalog, pages, multi-page count
    pdf_bytes = pdf_file.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert pdf_bytes.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in pdf_bytes
    assert b"/Type /Pages" in pdf_bytes
    assert b"/Count 4" in pdf_bytes or b"/Count 5" in pdf_bytes

    # ICS checks
    ics_text = ics_file.read_text(encoding="utf-8")
    assert "BEGIN:VCALENDAR" in ics_text
    assert "END:VCALENDAR" in ics_text
    assert ics_text.count("BEGIN:VEVENT") >= 10

    # Native Paladio .trip round-trip via real TripUnpacker
    backend_dir = str(REPO_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    try:
        from app.trip_package.unpacker import TripUnpacker
    except ImportError:
        pytest.skip("Backend package dependencies unavailable in this interpreter.")

    unpacker = TripUnpacker(trip_file)
    ok, mismatches = unpacker.verify_integrity()
    assert ok is True, mismatches
    assert mismatches == []
    unpacked = unpacker.unpack()
    assert unpacked["manifest"].destination == "Paris"
    assert unpacked["manifest"].title == "Test City Cultural Weekend"
    assert len(unpacked["itinerary"]["days"]) == 2


def test_packager_builds_agensi_compliant_zip(tmp_path: Path) -> None:
    zip_path = tmp_path / "paladio-trip-planner.zip"
    res = subprocess.run(
        [
            sys.executable,
            str(PACKAGER),
            "--version",
            "9.9.9",
            "--output",
            str(zip_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert zip_path.is_file()
    assert zip_path.stat().st_size < 50 * 1024 * 1024

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        assert "SKILL.md" in names
        assert "assets/workspace_template.html" in names
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
        skill_md = zf.read("SKILL.md").decode("utf-8")
        assert 'version: "9.9.9"' in skill_md
        assert "name: paladio-trip-planner" in skill_md
        assert "100 EUR / day" in skill_md
        assert "City Center" in skill_md
        assert "use defaults" in skill_md
        assert "-demo-url.txt" in skill_md
        assert "#import_trip=" in skill_md
        assert "-dossier.pdf" in skill_md
        assert "-workspace.html" in skill_md


def test_pdf_handles_multichar_unicode_replacements(tmp_path: Path) -> None:
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    from render_pdf import _pdf_safe_bytes, generate_pdf

    stress = "Rome \u2014 Test \u2013 \u2026 \u2192 \u2794 \u22653 \u22645 \u2713 \u20ac16 \u201csmart\u201d \u6771\u4eac\x00"
    encoded = _pdf_safe_bytes(stress)
    assert b"--" in encoded
    assert b"..." in encoded
    assert b"->" in encoded
    assert b">=3" in encoded
    assert b"<=5" in encoded
    assert b"OK" in encoded
    assert b"\x00" not in encoded

    data = _sample_candidates()
    data["title"] = "Rome \u2014 Local Gems & Art"
    data["prompt"] = stress
    data["candidates"][0]["notes"] = stress
    cand_path = tmp_path / "candidates.json"
    itin_path = tmp_path / "itinerary.json"
    pdf_path = tmp_path / "unicode.pdf"
    cand_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    assert (
        _run_script(
            "optimize_trip.py", [str(cand_path), "-o", str(itin_path)]
        ).returncode
        == 0
    )
    itinerary = json.loads(itin_path.read_text(encoding="utf-8"))
    generate_pdf(itinerary, str(pdf_path))
    raw = pdf_path.read_bytes()
    assert raw.startswith(b"%PDF-1.4")
    assert raw.rstrip().endswith(b"%%EOF")
