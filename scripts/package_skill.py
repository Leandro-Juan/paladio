#!/usr/bin/env python3
"""
Deterministic Packager & Validator for skills/paladio-trip-planner/.

Checks:
1. SKILL.md exists at skill root with valid YAML frontmatter (`name` and `description`).
2. `name` matches ^[a-z0-9]+(-[a-z0-9]+)*$ (1-64 chars); `description` <= 1,024 chars.
3. Every Python script under scripts/ imports only Python stdlib or sibling scripts.
4. Archive contains SKILL.md at the zip root (no wrapper directory), excludes
   __pycache__, *.pyc, and dotfiles, and stays strictly under 50 MB.

Usage:
    python3 scripts/package_skill.py [--version 3.1.0] [--output dist/paladio-trip-planner.zip]
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
import zipfile
from pathlib import Path

MAX_ZIP_BYTES = 50 * 1024 * 1024
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
DEFAULT_SKILL_DIR = (
    Path(__file__).resolve().parent.parent / "skills" / "paladio-trip-planner"
)
DEFAULT_OUTPUT = (
    Path(__file__).resolve().parent.parent / "dist" / "paladio-trip-planner.zip"
)


class SkillPackageError(ValueError):
    """Raised when skill validation fails."""


def _parse_frontmatter(md_text: str) -> tuple[dict[str, str], str]:
    if not md_text.startswith("---\n"):
        raise SkillPackageError("SKILL.md must begin with YAML frontmatter '---'.")
    end_idx = md_text.find("\n---\n", 4)
    if end_idx == -1:
        raise SkillPackageError("SKILL.md frontmatter is missing closing '---'.")
    fm_block = md_text[4:end_idx]
    fields: dict[str, str] = {}
    for raw_line in fm_block.splitlines():
        if not raw_line.strip() or raw_line.startswith((" ", "\t", "#")):
            continue
        if ":" in raw_line:
            key, val = raw_line.split(":", 1)
            fields[key.strip()] = val.strip().strip('"').strip("'")
    return fields, fm_block


def validate_frontmatter(skill_dir: Path) -> tuple[str, str]:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        raise SkillPackageError(f"Missing required SKILL.md at {skill_md}")
    text = skill_md.read_text(encoding="utf-8")
    fields, _ = _parse_frontmatter(text)
    name = fields.get("name", "")
    desc = fields.get("description", "")
    if not name or len(name) > 64 or not NAME_RE.match(name):
        raise SkillPackageError(
            f"Invalid frontmatter 'name': '{name}' (must match ^[a-z0-9]+(-[a-z0-9]+)*$, 1-64 chars)."
        )
    if not desc or len(desc) > 1024:
        raise SkillPackageError(
            f"Invalid frontmatter 'description' length: {len(desc)} (must be 1-1024 chars)."
        )
    return name, desc


def validate_stdlib_only(scripts_dir: Path) -> None:
    if not scripts_dir.is_dir():
        return
    sibling_modules = {p.stem for p in scripts_dir.glob("*.py")}
    stdlib = set(sys.stdlib_module_names)
    for py_file in sorted(scripts_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    if root_mod not in stdlib and root_mod not in sibling_modules:
                        raise SkillPackageError(
                            f"Forbidden non-stdlib import '{alias.name}' in {py_file.name}."
                        )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                root_mod = node.module.split(".")[0]
                if root_mod not in stdlib and root_mod not in sibling_modules:
                    raise SkillPackageError(
                        f"Forbidden non-stdlib import '{node.module}' in {py_file.name}."
                    )


def _stamp_version_in_skill_md(md_text: str, version: str) -> str:
    """Updates metadata.version in memory without mutating repository files."""
    pattern = re.compile(r'(^\s*version:\s*)"?[^"\n]+"?\s*$', re.MULTILINE)
    if not pattern.search(md_text):
        raise SkillPackageError(
            "Could not locate 'version:' inside SKILL.md frontmatter to stamp."
        )
    return pattern.sub(rf'\1"{version}"', md_text, count=1)


def build_zip(
    skill_dir: Path = DEFAULT_SKILL_DIR,
    output_path: Path = DEFAULT_OUTPUT,
    version: str | None = None,
) -> Path:
    name, _ = validate_frontmatter(skill_dir)
    validate_stdlib_only(skill_dir / "scripts")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    files_to_pack: list[tuple[Path, str]] = []
    for root, dirs, files in os.walk(skill_dir):
        dirs[:] = sorted(
            d for d in dirs if d != "__pycache__" and not d.startswith(".")
        )
        for fname in sorted(files):
            if fname.startswith(".") or fname.endswith((".pyc", ".pyo")):
                continue
            full = Path(root) / fname
            rel = full.relative_to(skill_dir).as_posix()
            files_to_pack.append((full, rel))

    # Fixed timestamp for deterministic zip output
    fixed_dt = (2026, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for full, rel in files_to_pack:
            info = zipfile.ZipInfo(rel, date_time=fixed_dt)
            info.compress_type = zipfile.ZIP_DEFLATED
            if rel.endswith(".py"):
                info.external_attr = 0o100755 << 16
            else:
                info.external_attr = 0o100644 << 16

            if rel == "SKILL.md" and version:
                stamped = _stamp_version_in_skill_md(
                    full.read_text(encoding="utf-8"), version
                )
                zf.writestr(info, stamped.encode("utf-8"))
            else:
                zf.writestr(info, full.read_bytes())

    size_bytes = output_path.stat().st_size
    if size_bytes >= MAX_ZIP_BYTES:
        output_path.unlink(missing_ok=True)
        raise SkillPackageError(
            f"Archive size ({size_bytes} bytes) exceeds 50 MB Agensi limit."
        )

    print(
        f"Packaged '{name}' ({len(files_to_pack)} files, {size_bytes / 1024:.1f} KB"
        + (f", v{version}" if version else "")
        + f") -> {output_path}"
    )
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate and package skills/paladio-trip-planner/ into an Agensi-ready zip."
    )
    parser.add_argument(
        "--skill-dir",
        type=Path,
        default=DEFAULT_SKILL_DIR,
        help="Path to skill source directory",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output .zip path",
    )
    parser.add_argument(
        "--version",
        help="Optional version string to stamp into SKILL.md inside the archive",
    )
    args = parser.parse_args()

    try:
        build_zip(
            skill_dir=args.skill_dir, output_path=args.output, version=args.version
        )
    except (OSError, SkillPackageError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
