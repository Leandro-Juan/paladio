#!/usr/bin/env python3
"""
Pure-Python Vector PDF 1.4 Expedition Dossier Generator for Paladio.

Strictly styled with Paladio's Sandstone & Petrol design tokens and modeled on
frontend/src/components/trip-workspace/TripPrintDossier.tsx.
Zero external dependencies (Python 3.10+ stdlib only).

Usage:
    python3 render_pdf.py itinerary.json --output dossier.pdf [--audit audit.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import unicodedata
import zlib
from typing import Any

# A4 portrait dimensions in PDF points (1 pt = 1/72 in)
PAGE_W = 595.28
PAGE_H = 841.89
MARGIN_X = 36.0
MARGIN_TOP = 36.0
MARGIN_BOTTOM = 42.0
CONTENT_W = PAGE_W - 2.0 * MARGIN_X

# Paladio "Sandstone & Petrol" tokens (from frontend/src/app/globals.css)
C_CANVAS = (0.961, 0.937, 0.922)  # #F5EFEB
C_CARD = (0.980, 0.965, 0.941)  # #FAF6F0
C_WHITE = (1.000, 1.000, 1.000)  # #FFFFFF
C_BORDER = (0.886, 0.851, 0.800)  # #E2D9CC
C_BORDER_STRONG = (0.780, 0.745, 0.690)
C_TEXT = (0.102, 0.169, 0.196)  # #1A2B32
C_MUTED = (0.337, 0.420, 0.463)  # #566B76
C_PETROL = (0.059, 0.298, 0.361)  # #0F4C5C
C_PETROL_DEEP = (0.039, 0.212, 0.259)  # #0A3642
C_TEAL_MID = (0.106, 0.561, 0.651)  # #1B8FA6
C_TEAL_SOFT = (0.486, 0.769, 0.820)  # #7CC4D1
C_GOLD = (0.886, 0.702, 0.235)  # #E2B33C
C_GOLD_TEXT = (0.478, 0.353, 0.000)  # #7A5A00
C_GOLD_BG = (0.984, 0.945, 0.839)  # #FBF1D6
C_SUCCESS = (0.122, 0.478, 0.302)  # #1F7A4D
C_SUCCESS_BG = (0.886, 0.949, 0.914)
C_DANGER = (0.702, 0.149, 0.118)  # #B3261E
C_DANGER_BG = (0.976, 0.898, 0.894)

# Semantic category badge pairs (bg, fg)
CATEGORY_COLORS: dict[
    str, tuple[tuple[float, float, float], tuple[float, float, float]]
] = {
    "sightseeing": ((0.929, 0.906, 0.973), (0.357, 0.247, 0.627)),  # #EDE7F8 / #5B3FA0
    "food": ((0.988, 0.922, 0.816), (0.541, 0.322, 0.000)),  # #FCEBD0 / #8A5200
    "lodging": ((0.890, 0.925, 0.976), (0.118, 0.310, 0.604)),  # #E3ECF9 / #1E4F9A
    "transit": ((0.867, 0.941, 0.941), (0.043, 0.373, 0.420)),  # #DDF0F0 / #0B5F6B
    "other": ((0.914, 0.925, 0.937), (0.278, 0.333, 0.412)),  # #E9ECEF / #475569
}

DAY_ACCENTS: list[tuple[float, float, float]] = [
    (0.059, 0.298, 0.361),  # #0F4C5C Petrol
    (0.106, 0.561, 0.651),  # #1B8FA6 Ocean
    (0.769, 0.478, 0.000),  # Amber
    (0.357, 0.247, 0.627),  # Violet
    (0.122, 0.478, 0.302),  # Emerald
    (0.702, 0.149, 0.118),  # Crimson
]


def _category_bucket(category: str, is_meal: bool = False) -> str:
    if is_meal:
        return "food"
    c = (category or "").lower()
    if any(
        k in c
        for k in (
            "restaurant",
            "cafe",
            "café",
            "bakery",
            "food",
            "bistro",
            "bar",
            "market",
            "meal",
        )
    ):
        return "food"
    if any(k in c for k in ("hotel", "hostel", "lodging", "stay", "accommodation")):
        return "lodging"
    if any(
        k in c
        for k in ("airport", "station", "transit", "ferry", "train", "metro", "bus")
    ):
        return "transit"
    if any(
        k in c
        for k in (
            "museum",
            "gallery",
            "landmark",
            "monument",
            "park",
            "viewpoint",
            "cathedral",
            "palace",
            "plaza",
            "square",
            "exhibition",
            "historic",
            "neighborhood",
        )
    ):
        return "sightseeing"
    return "other"


def _pdf_safe_bytes(text: str) -> bytes:
    """Encodes text to WinAnsi (cp1252) with clean ASCII fallback for unsupported chars."""
    replacements = {
        "\u2013": "-",
        "\u2014": "--",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "\xb7",
        "\u2026": "...",
        "\u2192": "->",
        "\u2794": "->",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2713": "OK",
        "\u00a0": " ",
    }
    out = []
    for ch in str(text):
        if ord(ch) < 32 and ch not in ("\t",):
            continue
        repl = replacements.get(ch, ch)
        for rch in repl:
            try:
                out.append(rch.encode("cp1252"))
            except UnicodeEncodeError:
                norm = unicodedata.normalize("NFKD", rch).encode("ascii", "ignore")
                out.append(norm if norm else b"?")
    return b"".join(out)


def _pdf_escape(raw: bytes) -> bytes:
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _est_text_width(text: str, font_key: str, size: float) -> float:
    """Conservative glyph width estimation for Helvetica / Courier."""
    if font_key in ("F3", "F4"):
        return len(text) * size * 0.60
    factor = 0.56 if font_key == "F2" else 0.52
    return len(text) * size * factor


def _wrap_text(text: str, font_key: str, size: float, max_width: float) -> list[str]:
    """Word-wraps a string to fit within max_width PDF points."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    words = cleaned.split(" ")
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = word if not cur else f"{cur} {word}"
        if _est_text_width(trial, font_key, size) <= max_width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            if _est_text_width(word, font_key, size) > max_width:
                chunk_len = max(8, int(max_width / max(size * 0.56, 1.0)))
                while len(word) > chunk_len:
                    lines.append(word[:chunk_len])
                    word = word[chunk_len:]
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _truncate(text: str, font_key: str, size: float, max_width: float) -> str:
    s = " ".join(str(text or "").split())
    if _est_text_width(s, font_key, size) <= max_width:
        return s
    while len(s) > 3 and _est_text_width(s + "...", font_key, size) > max_width:
        s = s[:-1]
    return s.rstrip() + "..."


class _PdfCanvas:
    """Lightweight PDF 1.4 vector page builder (origin converted to top-left)."""

    def __init__(self, footer_left: str) -> None:
        self.pages: list[list[bytes]] = []
        self.cur: list[bytes] = []
        self.footer_left = footer_left
        self.y = MARGIN_TOP
        self.new_page(fill_canvas=False)

    def _py(self, top_y: float) -> float:
        return PAGE_H - top_y

    def new_page(self, fill_canvas: bool = False) -> None:
        if self.cur:
            self.pages.append(self.cur)
        self.cur = []
        self.y = MARGIN_TOP
        if fill_canvas:
            self.rect(0, 0, PAGE_W, PAGE_H, fill=C_CANVAS)

    def ensure_space(self, height: float) -> None:
        if self.y + height > PAGE_H - MARGIN_BOTTOM:
            self.new_page(fill_canvas=False)

    def rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        fill: tuple[float, float, float] | None = None,
        stroke: tuple[float, float, float] | None = None,
        line_width: float = 0.75,
    ) -> None:
        py = PAGE_H - (y + h)
        parts: list[str] = ["q"]
        if stroke is not None:
            parts.append(
                f"{line_width:.2f} w {stroke[0]:.3f} {stroke[1]:.3f} {stroke[2]:.3f} RG"
            )
        if fill is not None:
            parts.append(f"{fill[0]:.3f} {fill[1]:.3f} {fill[2]:.3f} rg")
        parts.append(f"{x:.2f} {py:.2f} {w:.2f} {h:.2f} re")
        if fill is not None and stroke is not None:
            parts.append("B")
        elif fill is not None:
            parts.append("f")
        elif stroke is not None:
            parts.append("S")
        parts.append("Q")
        self.cur.append(" ".join(parts).encode("ascii"))

    def line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        color: tuple[float, float, float],
        width: float = 0.75,
    ) -> None:
        cmd = (
            f"q {width:.2f} w {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG "
            f"{x1:.2f} {self._py(y1):.2f} m {x2:.2f} {self._py(y2):.2f} l S Q"
        )
        self.cur.append(cmd.encode("ascii"))

    def circle(
        self,
        cx: float,
        cy: float,
        r: float,
        fill: tuple[float, float, float],
    ) -> None:
        # 4-segment cubic Bezier circle approximation
        k = 0.55228475 * r
        pcy = self._py(cy)
        cmds = [
            "q",
            f"{fill[0]:.3f} {fill[1]:.3f} {fill[2]:.3f} rg",
            f"{cx + r:.2f} {pcy:.2f} m",
            f"{cx + r:.2f} {pcy + k:.2f} {cx + k:.2f} {pcy + r:.2f} {cx:.2f} {pcy + r:.2f} c",
            f"{cx - k:.2f} {pcy + r:.2f} {cx - r:.2f} {pcy + k:.2f} {cx - r:.2f} {pcy:.2f} c",
            f"{cx - r:.2f} {pcy - k:.2f} {cx - k:.2f} {pcy - r:.2f} {cx:.2f} {pcy - r:.2f} c",
            f"{cx + k:.2f} {pcy - r:.2f} {cx + r:.2f} {pcy - k:.2f} {cx + r:.2f} {pcy:.2f} c",
            "f Q",
        ]
        self.cur.append(" ".join(cmds).encode("ascii"))

    def text(
        self,
        x: float,
        y: float,
        content: str,
        font: str = "F1",
        size: float = 9.0,
        color: tuple[float, float, float] = C_TEXT,
        align: str = "left",
    ) -> None:
        if not content:
            return
        draw_x = x
        if align == "right":
            draw_x = x - _est_text_width(content, font, size)
        elif align == "center":
            draw_x = x - _est_text_width(content, font, size) / 2.0
        escaped = _pdf_escape(_pdf_safe_bytes(content))
        prefix = (
            f"q {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg "
            f"BT /{font} {size:.2f} Tf 1 0 0 1 {draw_x:.2f} {self._py(y):.2f} Tm ("
        ).encode("ascii")
        self.cur.append(prefix + escaped + b") Tj ET Q")

    def pill(
        self,
        x: float,
        y: float,
        label: str,
        bg: tuple[float, float, float],
        fg: tuple[float, float, float],
        size: float = 6.5,
        pad_x: float = 5.0,
        height: float = 12.0,
    ) -> float:
        text_w = _est_text_width(label, "F4", size)
        w = text_w + 2.0 * pad_x
        self.rect(x, y, w, height, fill=bg)
        self.text(x + pad_x, y + height - 3.3, label, font="F4", size=size, color=fg)
        return w

    def barcode(
        self, x: float, y: float, width: float, height: float, seed: str
    ) -> None:
        """Deterministic Paladio boarding-pass barcode stripe."""
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        bits: list[int] = []
        for b in digest:
            for shift in range(8):
                bits.append((b >> shift) & 1)
        # Repeat pattern cleanly across width
        bar_x = x
        idx = 0
        while bar_x < x + width - 1.5:
            bit = bits[idx % len(bits)]
            bar_w = 1.4 if bit == 1 else 2.2
            if bar_x + bar_w > x + width:
                break
            if idx % 2 == 0:
                color = C_PETROL if (bit == 1) else C_TEXT
                self.rect(bar_x, y, bar_w, height, fill=color)
            bar_x += bar_w + 1.1
            idx += 1

    def finalize(self) -> bytes:
        if self.cur:
            self.pages.append(self.cur)
            self.cur = []

        total_pages = len(self.pages)
        # Add footer strip to every page
        for p_idx, page_cmds in enumerate(self.pages, start=1):
            self.cur = page_cmds
            fy = PAGE_H - 22.0
            self.line(MARGIN_X, fy - 10.0, PAGE_W - MARGIN_X, fy - 10.0, C_BORDER, 0.5)
            self.text(
                MARGIN_X,
                fy,
                self.footer_left,
                font="F3",
                size=6.8,
                color=C_MUTED,
            )
            self.text(
                PAGE_W - MARGIN_X,
                fy,
                f"PAGE {p_idx} OF {total_pages}",
                font="F4",
                size=6.8,
                color=C_MUTED,
                align="right",
            )
        self.cur = []

        # Assemble PDF objects
        objects: list[bytes] = []

        def add_obj(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        catalog_id = add_obj(b"")  # placeholder 1
        pages_id = add_obj(b"")  # placeholder 2
        f1_id = add_obj(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
        )
        f2_id = add_obj(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
        )
        f3_id = add_obj(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>"
        )
        f4_id = add_obj(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier-Bold /Encoding /WinAnsiEncoding >>"
        )
        font_dict = (
            f"<< /F1 {f1_id} 0 R /F2 {f2_id} 0 R /F3 {f3_id} 0 R /F4 {f4_id} 0 R >>"
        ).encode("ascii")

        page_ids: list[int] = []
        for page_cmds in self.pages:
            stream_data = b"\n".join(page_cmds) + b"\n"
            compressed = zlib.compress(stream_data, level=6)
            content_id = add_obj(
                f"<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode(
                    "ascii"
                )
                + compressed
                + b"\nendstream"
            )
            page_id = add_obj(
                (
                    f"<< /Type /Page /Parent {pages_id} 0 R "
                    f"/MediaBox [0 0 {PAGE_W:.2f} {PAGE_H:.2f}] "
                    f"/Resources << /Font {font_dict.decode('ascii')} >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
            page_ids.append(page_id)

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode(
            "ascii"
        )
        objects[pages_id - 1] = (
            f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
        )

        # Serialize with exact xref byte offsets
        buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for obj_num, body in enumerate(objects, start=1):
            offsets.append(len(buf))
            buf.extend(f"{obj_num} 0 obj\n".encode("ascii"))
            buf.extend(body)
            buf.extend(b"\nendobj\n")

        xref_pos = len(buf)
        buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        buf.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

        buf.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
                f"startxref\n{xref_pos}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(buf)


def generate_pdf(
    itinerary: dict[str, Any],
    output_path: str,
    audit: dict[str, Any] | None = None,
) -> str:
    """Renders an A4 Paladio Expedition Dossier PDF matching TripPrintDossier styling."""
    title = str(
        itinerary.get("title") or f"{itinerary.get('destination', 'Trip')} Expedition"
    )
    dest = str(itinerary.get("destination") or "Destination")
    mission_id = str(itinerary.get("mission_id") or "PLD-EXPEDITION")
    currency = str(itinerary.get("currency") or "EUR")
    budget = itinerary.get("budget")
    start_date = itinerary.get("start_date") or "Flexible"
    end_date = itinerary.get("end_date") or start_date
    days = itinerary.get("days") or []
    summary = itinerary.get("summary") or {}
    hotel = itinerary.get("hotel")
    prompt = str(itinerary.get("prompt") or "")
    tz = itinerary.get("timezone")

    total_cost = float(summary.get("estimated_cost") or 0.0)
    total_walk = float(summary.get("total_walking_km") or 0.0)
    total_stops = int(summary.get("total_stops") or 0)
    avg_zigzag = float(summary.get("avg_zigzag_ratio") or 1.0)

    footer_text = (
        f"PALADIO EXPEDITION DOSSIER // {mission_id} // github.com/Leandro-Juan/paladio"
    )
    pdf = _PdfCanvas(footer_left=footer_text)

    # ============================================================
    # PAGE 1: COVER & MISSION BRIEFING
    # ============================================================
    banner_h = 104.0
    pdf.rect(0, 0, PAGE_W, banner_h, fill=C_PETROL)
    pdf.rect(0, banner_h, PAGE_W, 4.0, fill=C_GOLD)

    pdf.text(
        MARGIN_X,
        31.0,
        "PALADIO  //  EXPEDITION DOSSIER",
        font="F4",
        size=8.0,
        color=C_TEAL_SOFT,
    )
    pdf.text(
        MARGIN_X,
        62.0,
        _truncate(title, "F2", 24.0, CONTENT_W - 145.0),
        font="F2",
        size=24.0,
        color=C_WHITE,
    )
    meta_line = f"{dest.upper()}  |  {start_date}" + (
        f" to {end_date}" if end_date != start_date else ""
    )
    pdf.text(
        MARGIN_X,
        84.0,
        _truncate(meta_line, "F3", 8.5, CONTENT_W - 145.0),
        font="F3",
        size=8.5,
        color=(0.85, 0.93, 0.95),
    )

    # Right-aligned Mission Identifier badge
    pdf.text(
        PAGE_W - MARGIN_X,
        31.0,
        "MISSION IDENTIFIER",
        font="F4",
        size=6.8,
        color=C_TEAL_SOFT,
        align="right",
    )
    pdf.text(
        PAGE_W - MARGIN_X,
        48.0,
        mission_id,
        font="F4",
        size=12.0,
        color=C_WHITE,
        align="right",
    )
    if tz:
        pdf.text(
            PAGE_W - MARGIN_X,
            63.0,
            f"TZ: {tz}",
            font="F3",
            size=7.0,
            color=C_TEAL_SOFT,
            align="right",
        )
    pace_label = str(itinerary.get("pace") or "balanced").upper()
    pdf.text(
        PAGE_W - MARGIN_X,
        84.0,
        f"PACE: {pace_label}",
        font="F4",
        size=7.5,
        color=C_GOLD,
        align="right",
    )

    pdf.y = banner_h + 22.0

    # 4-Column Destination Corridor & Dates Bar
    bar_h = 56.0
    pdf.rect(
        MARGIN_X, pdf.y, CONTENT_W, bar_h, fill=C_CARD, stroke=C_BORDER, line_width=0.8
    )
    col_w = CONTENT_W / 4.0
    corridor_items = [
        ("DESTINATION", _truncate(dest, "F2", 11.0, col_w - 18.0)),
        (
            "DATE WINDOW",
            _truncate(f"{start_date} - {end_date}", "F4", 7.8, col_w - 16.0),
        ),
        ("DURATION", f"{len(days)} DAY" + ("S" if len(days) != 1 else "")),
        ("WAYPOINTS", f"{total_stops} STOPS"),
    ]
    for i, (label, val) in enumerate(corridor_items):
        cx = MARGIN_X + i * col_w
        if i > 0:
            pdf.line(cx, pdf.y + 10.0, cx, pdf.y + bar_h - 10.0, C_BORDER, 0.6)
        pdf.text(cx + 10.0, pdf.y + 18.0, label, font="F4", size=6.5, color=C_MUTED)
        pdf.text(
            cx + 10.0,
            pdf.y + 39.0,
            val,
            font="F2" if i != 1 else "F4",
            size=11.0 if i != 1 else 7.8,
            color=C_TEXT,
        )
    pdf.y += bar_h + 18.0

    # Financial & Logistics KPI Strip (3 cards matching TripPrintDossier)
    gap = 10.0
    kpi_w = (CONTENT_W - 2.0 * gap) / 3.0
    kpi_h = 62.0
    budget_label = (
        f"{float(budget):.2f} {currency}" if budget is not None else "FLEXIBLE"
    )
    variance = summary.get("budget_variance")
    if variance is not None:
        v_num = float(variance)
        var_text = (f"+{v_num:.2f}" if v_num >= 0 else f"{v_num:.2f}") + f" {currency}"
        var_color = C_SUCCESS if v_num >= 0 else C_DANGER
    else:
        var_text = f"{total_walk:.1f} km walk"
        var_color = C_PETROL

    kpis = [
        ("TARGET BUDGET", budget_label, C_TEXT, f"Currency: {currency}"),
        (
            "ESTIMATED ITINERARY",
            f"{total_cost:.2f} {currency}",
            C_PETROL,
            f"Avg zigzag ratio: {avg_zigzag:.2f}",
        ),
        (
            "BUDGET VARIANCE" if variance is not None else "WALKING TOTAL",
            var_text,
            var_color,
            f"Total distance: {float(summary.get('total_distance_km') or 0.0):.1f} km",
        ),
    ]
    for i, (label, val, val_col, sub) in enumerate(kpis):
        kx = MARGIN_X + i * (kpi_w + gap)
        pdf.rect(kx, pdf.y, kpi_w, kpi_h, fill=C_WHITE, stroke=C_BORDER, line_width=0.8)
        pdf.rect(kx, pdf.y, 3.0, kpi_h, fill=C_PETROL if i != 2 else val_col)
        pdf.text(kx + 11.0, pdf.y + 18.0, label, font="F4", size=6.6, color=C_MUTED)
        pdf.text(kx + 11.0, pdf.y + 39.0, val, font="F2", size=14.0, color=val_col)
        pdf.text(kx + 11.0, pdf.y + 53.0, sub, font="F3", size=7.0, color=C_MUTED)
    pdf.y += kpi_h + 18.0

    # Mission Brief & Base Camp
    pdf.text(
        MARGIN_X,
        pdf.y + 8.0,
        "MISSION BRIEF & OBJECTIVES",
        font="F4",
        size=7.2,
        color=C_MUTED,
    )
    pdf.y += 14.0
    brief_text = prompt or (
        f"Deterministically optimized {len(days)}-day expedition across {dest}, "
        "clustered by neighborhood to minimize walking fatigue, preserve 3 daily meals, "
        "and avoid indoor museum burnout."
    )
    brief_lines = _wrap_text(brief_text, "F1", 9.5, CONTENT_W - 20.0)[:5]
    brief_h = max(44.0, len(brief_lines) * 14.0 + 18.0)
    pdf.rect(
        MARGIN_X,
        pdf.y,
        CONTENT_W,
        brief_h,
        fill=C_CARD,
        stroke=C_BORDER,
        line_width=0.7,
    )
    by = pdf.y + 17.0
    for ln in brief_lines:
        pdf.text(MARGIN_X + 10.0, by, ln, font="F1", size=9.5, color=C_TEXT)
        by += 14.0
    pdf.y += brief_h + 16.0

    if hotel:
        pdf.rect(
            MARGIN_X,
            pdf.y,
            CONTENT_W,
            38.0,
            fill=C_WHITE,
            stroke=C_BORDER,
            line_width=0.7,
        )
        pdf.pill(
            MARGIN_X + 10.0,
            pdf.y + 12.0,
            "BASE CAMP",
            CATEGORY_COLORS["lodging"][0],
            CATEGORY_COLORS["lodging"][1],
            size=6.2,
            height=13.0,
        )
        pdf.text(
            MARGIN_X + 68.0,
            pdf.y + 18.0,
            _truncate(hotel["name"], "F2", 10.0, CONTENT_W - 85.0),
            font="F2",
            size=10.0,
            color=C_TEXT,
        )
        addr = hotel.get("address") or f"{hotel['lat']:.4f}, {hotel['lon']:.4f}"
        pdf.text(
            MARGIN_X + 68.0,
            pdf.y + 30.0,
            _truncate(addr, "F3", 7.2, CONTENT_W - 85.0),
            font="F3",
            size=7.2,
            color=C_MUTED,
        )
        pdf.y += 52.0

    # Realism Audit Stamp (if provided)
    if audit:
        score = float(audit.get("score") or 0.0)
        verdict = str(audit.get("verdict") or "")
        dims = audit.get("dimension_scores") or {}
        stamp_h = 98.0
        pdf.rect(
            MARGIN_X,
            pdf.y,
            CONTENT_W,
            stamp_h,
            fill=C_WHITE,
            stroke=C_PETROL,
            line_width=1.0,
        )
        # Left score box
        box_w = 112.0
        pdf.rect(MARGIN_X, pdf.y, box_w, stamp_h, fill=C_PETROL)
        pdf.text(
            MARGIN_X + box_w / 2.0,
            pdf.y + 22.0,
            "REALISM SCORE",
            font="F4",
            size=6.8,
            color=C_TEAL_SOFT,
            align="center",
        )
        pdf.text(
            MARGIN_X + box_w / 2.0,
            pdf.y + 58.0,
            f"{score:.1f}",
            font="F2",
            size=30.0,
            color=C_WHITE,
            align="center",
        )
        pdf.text(
            MARGIN_X + box_w / 2.0,
            pdf.y + 72.0,
            "OUT OF 10.0",
            font="F3",
            size=6.8,
            color=C_TEAL_SOFT,
            align="center",
        )
        pdf.text(
            MARGIN_X + box_w / 2.0,
            pdf.y + 88.0,
            _truncate(verdict.upper(), "F4", 6.2, box_w - 10.0),
            font="F4",
            size=6.2,
            color=C_GOLD,
            align="center",
        )

        # 5 mini dimension bars
        dim_specs = [
            (
                "Route & Walking Efficiency",
                float(dims.get("route_walking") or 0.0),
                3.5,
            ),
            ("Prompt & Intent Alignment", float(dims.get("prompt_intent") or 0.0), 2.0),
            ("3-Meal Biology & Cadence", float(dims.get("meals") or 0.0), 2.0),
            (
                "Diversity & Anti-Fatigue",
                float(dims.get("diversity_fatigue") or 0.0),
                1.5,
            ),
            ("Hours & Pacing Feasibility", float(dims.get("hours_pacing") or 0.0), 1.0),
        ]
        dy = pdf.y + 16.0
        bar_x = MARGIN_X + box_w + 150.0
        bar_max_w = CONTENT_W - box_w - 205.0
        for label, val, max_v in dim_specs:
            pdf.text(
                MARGIN_X + box_w + 14.0,
                dy + 6.0,
                label,
                font="F1",
                size=8.0,
                color=C_TEXT,
            )
            pdf.rect(bar_x, dy, bar_max_w, 7.0, fill=C_CANVAS)
            ratio = max(0.0, min(1.0, val / max_v))
            bar_col = (
                C_SUCCESS
                if ratio >= 0.85
                else (C_TEAL_MID if ratio >= 0.65 else C_GOLD)
            )
            pdf.rect(bar_x, dy, bar_max_w * ratio, 7.0, fill=bar_col)
            pdf.text(
                PAGE_W - MARGIN_X - 10.0,
                dy + 6.0,
                f"{val:.1f}/{max_v:.1f}",
                font="F4",
                size=7.2,
                color=C_MUTED,
                align="right",
            )
            dy += 16.0
        pdf.y += stamp_h + 18.0

    # Daily Overview & Weather Strip
    if days:
        pdf.text(
            MARGIN_X,
            pdf.y + 8.0,
            "EXPEDITION OVERVIEW & WEATHER",
            font="F4",
            size=7.2,
            color=C_MUTED,
        )
        pdf.y += 14.0
        for d in days[:8]:
            pdf.ensure_space(22.0)
            st = d.get("stats") or {}
            w = d.get("weather")
            weather_str = (
                f"{w.get('condition', '')} {w['temp_min_c']}-{w['temp_max_c']}C"
                if w and w.get("temp_max_c") is not None
                else (w.get("condition", "") if w else "No forecast")
            )
            pdf.rect(
                MARGIN_X,
                pdf.y,
                CONTENT_W,
                19.0,
                fill=C_CARD,
                stroke=C_BORDER,
                line_width=0.5,
            )
            accent = DAY_ACCENTS[(int(d.get("day", 1)) - 1) % len(DAY_ACCENTS)]
            pdf.rect(MARGIN_X, pdf.y, 4.0, 19.0, fill=accent)
            pdf.text(
                MARGIN_X + 10.0,
                pdf.y + 12.5,
                f"DAY {d.get('day')}",
                font="F4",
                size=7.5,
                color=accent,
            )
            pdf.text(
                MARGIN_X + 54.0,
                pdf.y + 12.5,
                _truncate(str(d.get("theme") or "Explore"), "F2", 8.0, 185.0),
                font="F2",
                size=8.0,
                color=C_TEXT,
            )
            pdf.text(
                MARGIN_X + 248.0,
                pdf.y + 12.5,
                _truncate(weather_str, "F3", 7.0, 120.0),
                font="F3",
                size=7.0,
                color=C_MUTED,
            )
            metrics = f"{st.get('stop_count', 0)} stops  |  {float(st.get('walking_km') or 0):.1f} km walk  |  {float(st.get('estimated_cost') or 0):.0f} {currency}"
            pdf.text(
                PAGE_W - MARGIN_X - 8.0,
                pdf.y + 12.5,
                metrics,
                font="F3",
                size=7.0,
                color=C_TEXT,
                align="right",
            )
            pdf.y += 22.0

    # Signature Paladio Barcode Stripe at bottom of cover page
    barcode_y = PAGE_H - 96.0
    if pdf.y < barcode_y - 16.0:
        pdf.line(
            MARGIN_X,
            barcode_y - 14.0,
            PAGE_W - MARGIN_X,
            barcode_y - 14.0,
            C_BORDER,
            0.6,
        )
        pdf.text(
            MARGIN_X,
            barcode_y - 3.0,
            "PALADIO // SELF-HOSTED TRAVEL ARCHIVE",
            font="F4",
            size=6.5,
            color=C_MUTED,
        )
        pdf.text(
            PAGE_W - MARGIN_X,
            barcode_y - 3.0,
            f"IMPORTABLE .TRIP  |  {mission_id}",
            font="F3",
            size=6.5,
            color=C_MUTED,
            align="right",
        )
        pdf.barcode(
            MARGIN_X,
            barcode_y + 4.0,
            CONTENT_W,
            28.0,
            f"{mission_id}:{dest}:{start_date}",
        )
        pdf.text(
            MARGIN_X,
            barcode_y + 46.0,
            "Generated deterministically by the Paladio Trip Planner Skill  --  https://github.com/Leandro-Juan/paladio",
            font="F3",
            size=6.8,
            color=C_MUTED,
        )

    # ============================================================
    # DAY-BY-DAY ITINERARY PAGES
    # ============================================================
    for d in days:
        pdf.new_page(fill_canvas=False)
        dnum = int(d.get("day") or 1)
        accent = DAY_ACCENTS[(dnum - 1) % len(DAY_ACCENTS)]
        st = d.get("stats") or {}
        w = d.get("weather")
        date_str = d.get("date") or ""
        theme = str(d.get("theme") or "City Exploration")

        # Day header banner
        hdr_h = 54.0
        pdf.rect(MARGIN_X, pdf.y, CONTENT_W, hdr_h, fill=C_PETROL)
        pdf.rect(MARGIN_X, pdf.y + hdr_h, CONTENT_W, 3.0, fill=C_GOLD)
        pdf.text(
            MARGIN_X + 14.0,
            pdf.y + 18.0,
            f"DAY {dnum}" + (f"  //  {date_str}" if date_str else ""),
            font="F4",
            size=7.5,
            color=C_TEAL_SOFT,
        )
        pdf.text(
            MARGIN_X + 14.0,
            pdf.y + 40.0,
            _truncate(theme, "F2", 16.0, CONTENT_W - 190.0),
            font="F2",
            size=16.0,
            color=C_WHITE,
        )

        stat_line_1 = f"{float(st.get('walking_km') or 0):.1f} km walk  |  {float(st.get('transit_km') or 0):.1f} km transit"
        stat_line_2 = f"Est. {float(st.get('estimated_cost') or 0):.2f} {currency}  |  Zigzag {float(st.get('zigzag_ratio') or 1.0):.2f}"
        pdf.text(
            PAGE_W - MARGIN_X - 12.0,
            pdf.y + 22.0,
            stat_line_1,
            font="F3",
            size=7.5,
            color=C_TEAL_SOFT,
            align="right",
        )
        pdf.text(
            PAGE_W - MARGIN_X - 12.0,
            pdf.y + 36.0,
            stat_line_2,
            font="F4",
            size=7.8,
            color=C_GOLD,
            align="right",
        )
        if w:
            w_str = f"Weather: {w.get('condition', '')}"
            if w.get("temp_max_c") is not None:
                w_str += f" ({w.get('temp_min_c')}-{w.get('temp_max_c')}C, {int(w.get('precip_prob') or 0)}% precip)"
            pdf.text(
                PAGE_W - MARGIN_X - 12.0,
                pdf.y + 48.0,
                _truncate(w_str, "F3", 6.5, 220.0),
                font="F3",
                size=6.5,
                color=(0.85, 0.93, 0.95),
                align="right",
            )
        pdf.y += hdr_h + 16.0

        stops = d.get("stops") or []
        for idx, stop in enumerate(stops, start=1):
            leg = stop.get("transit_from_previous")
            if leg:
                pdf.ensure_space(20.0)
                mode = str(leg.get("mode") or "walk").upper()
                leg_bg = (
                    CATEGORY_COLORS["transit"][0] if mode == "TRANSIT" else C_CANVAS
                )
                leg_fg = CATEGORY_COLORS["transit"][1] if mode == "TRANSIT" else C_MUTED
                pdf.line(
                    MARGIN_X + 21.0,
                    pdf.y,
                    MARGIN_X + 21.0,
                    pdf.y + 16.0,
                    C_BORDER_STRONG,
                    1.0,
                )
                leg_label = f"{mode}  {float(leg.get('distance_km') or 0):.2f} km  ({int(leg.get('duration_mins') or 0)} min)"
                pdf.pill(
                    MARGIN_X + 36.0,
                    pdf.y + 2.0,
                    leg_label,
                    leg_bg,
                    leg_fg,
                    size=6.3,
                    height=12.0,
                )
                pdf.y += 18.0

            notes_lines = _wrap_text(
                str(stop.get("notes") or ""), "F1", 8.0, CONTENT_W - 60.0
            )[:3]
            address_str = str(stop.get("address") or "")
            extra_lines = len(notes_lines) + (1 if address_str else 0)
            card_h = 44.0 + extra_lines * 11.5
            pdf.ensure_space(card_h + 8.0)

            pdf.rect(
                MARGIN_X,
                pdf.y,
                CONTENT_W,
                card_h,
                fill=C_WHITE,
                stroke=C_BORDER,
                line_width=0.75,
            )
            pdf.rect(MARGIN_X, pdf.y, 3.0, card_h, fill=accent)

            # Numbered pin badge
            pdf.circle(MARGIN_X + 21.0, pdf.y + 21.0, 10.0, accent)
            pdf.text(
                MARGIN_X + 21.0,
                pdf.y + 24.0,
                str(idx),
                font="F2",
                size=8.5,
                color=C_WHITE,
                align="center",
            )

            # Time range & title
            time_range = f"{stop.get('start_time', '--:--')} - {stop.get('end_time', '--:--')}  ({int(stop.get('duration_min') or 0)} min)"
            pdf.text(
                MARGIN_X + 40.0,
                pdf.y + 15.0,
                time_range,
                font="F4",
                size=7.2,
                color=C_MUTED,
            )

            bucket = _category_bucket(
                str(stop.get("category") or ""), bool(stop.get("is_meal"))
            )
            cat_bg, cat_fg = CATEGORY_COLORS[bucket]
            cat_label = str(
                stop.get("meal_type") or stop.get("category") or "stop"
            ).upper()
            pdf.pill(
                MARGIN_X + 168.0,
                pdf.y + 6.0,
                cat_label[:16],
                cat_bg,
                cat_fg,
                size=5.8,
                height=11.0,
            )

            # Right-aligned cost & rating
            cost = float(stop.get("estimated_cost") or 0.0)
            cost_str = "FREE" if cost <= 0.0 else f"{cost:.2f} {currency}"
            pdf.text(
                PAGE_W - MARGIN_X - 10.0,
                pdf.y + 15.0,
                cost_str,
                font="F4",
                size=7.8,
                color=C_PETROL if cost > 0 else C_SUCCESS,
                align="right",
            )
            if stop.get("rating") is not None:
                pdf.text(
                    PAGE_W - MARGIN_X - 10.0,
                    pdf.y + 28.0,
                    f"Rating {float(stop['rating']):.1f}/5",
                    font="F3",
                    size=6.8,
                    color=C_GOLD_TEXT,
                    align="right",
                )

            pdf.text(
                MARGIN_X + 40.0,
                pdf.y + 30.0,
                _truncate(
                    str(stop.get("name") or "Stop"), "F2", 11.0, CONTENT_W - 140.0
                ),
                font="F2",
                size=11.0,
                color=C_TEXT,
            )

            cy = pdf.y + 42.0
            if address_str:
                pdf.text(
                    MARGIN_X + 40.0,
                    cy,
                    _truncate(address_str, "F3", 7.0, CONTENT_W - 58.0),
                    font="F3",
                    size=7.0,
                    color=C_MUTED,
                )
                cy += 11.5
            for nl in notes_lines:
                pdf.text(MARGIN_X + 40.0, cy, nl, font="F1", size=8.0, color=C_TEXT)
                cy += 11.5

            pdf.y += card_h + 6.0

    # ============================================================
    # FINAL PAGE: SPENDING LEDGER & REALISM AUDIT
    # ============================================================
    pdf.new_page(fill_canvas=False)
    pdf.rect(MARGIN_X, pdf.y, CONTENT_W, 40.0, fill=C_PETROL)
    pdf.rect(MARGIN_X, pdf.y + 40.0, CONTENT_W, 3.0, fill=C_GOLD)
    pdf.text(
        MARGIN_X + 14.0,
        pdf.y + 25.0,
        "BUDGET BREAKDOWN & REALISM AUDIT",
        font="F2",
        size=13.5,
        color=C_WHITE,
    )
    pdf.y += 58.0

    # Category spend table
    pdf.text(
        MARGIN_X,
        pdf.y + 8.0,
        f"ESTIMATED SPENDING BY CATEGORY ({currency})",
        font="F4",
        size=7.2,
        color=C_MUTED,
    )
    pdf.y += 14.0
    cat_breakdown = summary.get("category_breakdown") or {}
    # Header row
    pdf.rect(
        MARGIN_X, pdf.y, CONTENT_W, 20.0, fill=C_CARD, stroke=C_BORDER, line_width=0.7
    )
    pdf.text(
        MARGIN_X + 10.0, pdf.y + 13.0, "CATEGORY", font="F4", size=7.0, color=C_MUTED
    )
    pdf.text(
        MARGIN_X + 260.0, pdf.y + 13.0, "STOPS", font="F4", size=7.0, color=C_MUTED
    )
    pdf.text(
        PAGE_W - MARGIN_X - 88.0,
        pdf.y + 13.0,
        f"SUBTOTAL ({currency})",
        font="F4",
        size=7.0,
        color=C_MUTED,
        align="right",
    )
    pdf.text(
        PAGE_W - MARGIN_X - 10.0,
        pdf.y + 13.0,
        "SHARE",
        font="F4",
        size=7.0,
        color=C_MUTED,
        align="right",
    )
    pdf.y += 20.0

    for cat_key, cat_info in sorted(
        cat_breakdown.items(), key=lambda kv: -float(kv[1].get("total") or 0.0)
    ):
        pdf.ensure_space(20.0)
        subtotal = float(cat_info.get("total") or 0.0)
        pct = (subtotal / total_cost * 100.0) if total_cost > 0 else 0.0
        pdf.rect(
            MARGIN_X,
            pdf.y,
            CONTENT_W,
            18.0,
            fill=C_WHITE,
            stroke=C_BORDER,
            line_width=0.4,
        )
        pdf.text(
            MARGIN_X + 10.0,
            pdf.y + 12.0,
            cat_key.title(),
            font="F2",
            size=8.2,
            color=C_TEXT,
        )
        pdf.text(
            MARGIN_X + 260.0,
            pdf.y + 12.0,
            str(cat_info.get("count", 0)),
            font="F3",
            size=8.0,
            color=C_MUTED,
        )
        pdf.text(
            PAGE_W - MARGIN_X - 88.0,
            pdf.y + 12.0,
            f"{subtotal:.2f}",
            font="F4",
            size=8.0,
            color=C_TEXT,
            align="right",
        )
        pdf.text(
            PAGE_W - MARGIN_X - 10.0,
            pdf.y + 12.0,
            f"{pct:.1f}%",
            font="F3",
            size=8.0,
            color=C_MUTED,
            align="right",
        )
        pdf.y += 18.0

    # Total row
    pdf.rect(
        MARGIN_X,
        pdf.y,
        CONTENT_W,
        20.0,
        fill=C_CARD,
        stroke=C_BORDER_STRONG,
        line_width=0.8,
    )
    pdf.text(
        MARGIN_X + 10.0,
        pdf.y + 13.0,
        "TOTAL ESTIMATED",
        font="F4",
        size=7.8,
        color=C_PETROL,
    )
    pdf.text(
        MARGIN_X + 260.0,
        pdf.y + 13.0,
        str(total_stops),
        font="F4",
        size=7.8,
        color=C_PETROL,
    )
    pdf.text(
        PAGE_W - MARGIN_X - 88.0,
        pdf.y + 13.0,
        f"{total_cost:.2f}",
        font="F4",
        size=8.5,
        color=C_PETROL,
        align="right",
    )
    pdf.text(
        PAGE_W - MARGIN_X - 10.0,
        pdf.y + 13.0,
        "100.0%",
        font="F4",
        size=7.8,
        color=C_PETROL,
        align="right",
    )
    pdf.y += 34.0

    if audit:
        pdf.ensure_space(120.0)
        pdf.text(
            MARGIN_X,
            pdf.y + 8.0,
            "TOP STRONGEST POINTS",
            font="F4",
            size=7.2,
            color=C_MUTED,
        )
        pdf.y += 14.0
        strengths = audit.get("strengths") or []
        if strengths:
            for s in strengths[:5]:
                lines = _wrap_text(s, "F1", 8.5, CONTENT_W - 28.0)
                bh = max(20.0, len(lines) * 11.5 + 10.0)
                pdf.ensure_space(bh + 4.0)
                pdf.rect(
                    MARGIN_X,
                    pdf.y,
                    CONTENT_W,
                    bh,
                    fill=C_SUCCESS_BG,
                    stroke=C_BORDER,
                    line_width=0.5,
                )
                pdf.rect(MARGIN_X, pdf.y, 3.0, bh, fill=C_SUCCESS)
                ly = pdf.y + 13.0
                for ln in lines:
                    pdf.text(MARGIN_X + 12.0, ly, ln, font="F1", size=8.5, color=C_TEXT)
                    ly += 11.5
                pdf.y += bh + 5.0
        pdf.y += 10.0

        pdf.ensure_space(40.0)
        pdf.text(
            MARGIN_X,
            pdf.y + 8.0,
            "REALISM DIAGNOSTICS",
            font="F4",
            size=7.2,
            color=C_MUTED,
        )
        pdf.y += 14.0
        flaws = audit.get("flaws") or []
        if not flaws:
            pdf.rect(
                MARGIN_X,
                pdf.y,
                CONTENT_W,
                24.0,
                fill=C_SUCCESS_BG,
                stroke=C_SUCCESS,
                line_width=0.6,
            )
            pdf.text(
                MARGIN_X + 12.0,
                pdf.y + 15.0,
                "No realism flaws detected. Route is physically feasible and well-paced.",
                font="F2",
                size=8.5,
                color=C_SUCCESS,
            )
            pdf.y += 30.0
        else:
            for f in flaws[:12]:
                sev = str(f.get("severity") or "LOW").upper()
                f_bg, f_fg = (
                    (C_DANGER_BG, C_DANGER)
                    if sev in ("CRITICAL", "HIGH")
                    else (C_GOLD_BG, C_GOLD_TEXT)
                )
                msg = f"({f.get('dimension', '')}) {f.get('issue', '')}"
                lines = _wrap_text(msg, "F1", 8.2, CONTENT_W - 76.0)
                bh = max(22.0, len(lines) * 11.0 + 10.0)
                pdf.ensure_space(bh + 4.0)
                pdf.rect(
                    MARGIN_X,
                    pdf.y,
                    CONTENT_W,
                    bh,
                    fill=C_WHITE,
                    stroke=C_BORDER,
                    line_width=0.5,
                )
                pdf.pill(
                    MARGIN_X + 8.0, pdf.y + 5.0, sev, f_bg, f_fg, size=6.0, height=11.0
                )
                ly = pdf.y + 14.0
                for ln in lines:
                    pdf.text(MARGIN_X + 64.0, ly, ln, font="F1", size=8.2, color=C_TEXT)
                    ly += 11.0
                pdf.y += bh + 5.0

    # Warnings (if any from optimizer)
    warnings = itinerary.get("warnings") or []
    if warnings:
        pdf.y += 10.0
        pdf.ensure_space(40.0)
        pdf.text(
            MARGIN_X,
            pdf.y + 8.0,
            "PLANNER NOTES & WARNINGS",
            font="F4",
            size=7.2,
            color=C_MUTED,
        )
        pdf.y += 14.0
        for wn in warnings[:10]:
            lines = _wrap_text(str(wn), "F1", 8.0, CONTENT_W - 22.0)
            bh = max(18.0, len(lines) * 11.0 + 8.0)
            pdf.ensure_space(bh + 4.0)
            pdf.rect(
                MARGIN_X,
                pdf.y,
                CONTENT_W,
                bh,
                fill=C_GOLD_BG,
                stroke=C_BORDER,
                line_width=0.5,
            )
            ly = pdf.y + 12.0
            for ln in lines:
                pdf.text(
                    MARGIN_X + 10.0, ly, ln, font="F1", size=8.0, color=C_GOLD_TEXT
                )
                ly += 11.0
            pdf.y += bh + 4.0

    raw_pdf = pdf.finalize()
    with open(output_path, "wb") as f:
        f.write(raw_pdf)
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a Paladio-styled vector A4 PDF Expedition Dossier."
    )
    parser.add_argument("itinerary", help="Path to itinerary.json")
    parser.add_argument("--audit", help="Optional path to audit.json")
    parser.add_argument("-o", "--output", default="dossier.pdf", help="Output PDF path")
    args = parser.parse_args()

    try:
        with open(args.itinerary, "r", encoding="utf-8") as f:
            itinerary = json.load(f)
        audit = None
        if args.audit:
            with open(args.audit, "r", encoding="utf-8") as f:
                audit = json.load(f)
        generate_pdf(itinerary, args.output, audit=audit)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"Generated Paladio PDF dossier -> {args.output}")


if __name__ == "__main__":
    main()
