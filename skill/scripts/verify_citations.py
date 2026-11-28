#!/usr/bin/env python3
"""Citation checker — thin wrapper around jetcite for bench memo verification.

Usage:
    python3 verify_citations.py --file memo.md
    python3 verify_citations.py --file memo.md --json
    echo "2024 ND 156" | python3 verify_citations.py

Output: structured citation data with source URLs and search hints. The
script only parses citations and builds URLs; it reads no local reference
tree and writes no cache. Reading and verifying the cited authority is done
by the caller (ndlaw MCP for North Dakota authority, CourtListener MCP or the
URL for everything else).
"""

import argparse
import json
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Locate jetcite: pip install, skill directory, or bail with instructions.
# ---------------------------------------------------------------------------
_JETCITE_SKILL = Path.home() / ".claude" / "skills" / "jetcite-skill" / "src"

try:
    from jetcite import Citation, CitationType, scan_text
except ImportError as _first_err:
    _import_err = _first_err
    if _JETCITE_SKILL.is_dir():
        sys.path.insert(0, str(_JETCITE_SKILL))
        try:
            from jetcite import Citation, CitationType, scan_text
            _import_err = None
        except ImportError as _skill_err:
            _import_err = _skill_err
    if _import_err is not None:
        print(
            f"ERROR: jetcite could not be imported ({_import_err}).\n"
            "Install it as a Claude skill:\n"
            "  https://github.com/jet52/jetcite\n"
            "Or install via pip (this also installs its dependencies):\n"
            "  pip install git+https://github.com/jet52/jetcite.git",
            file=sys.stderr,
        )
        sys.exit(1)

# ---------------------------------------------------------------------------
# Cite-type mapping: jetcite generic types -> legacy specific strings
# ---------------------------------------------------------------------------

_FEDERAL_REPORTERS = frozenset({
    "F.", "F.2d", "F.3d", "F.4th",
    "F. Supp.", "F. Supp. 2d", "F. Supp. 3d",
    "S. Ct.",
    "L. Ed.", "L. Ed. 2d",
    "B.R.", "F.R.D.", "Fed. Cl.", "M.J.", "Vet. App.", "T.C.", "F. App'x",
})


def _legacy_cite_type(c: Citation) -> str:
    """Map jetcite CitationType + jurisdiction + components to legacy cite_type."""
    if c.cite_type == CitationType.CASE:
        if c.jurisdiction == "nd" and "year" in c.components and "number" in c.components:
            return "nd_case"
        reporter = c.components.get("reporter", "")
        if reporter == "U.S.":
            return "us_supreme_court"
        if reporter in _FEDERAL_REPORTERS:
            return "federal_reporter"
        if "reporter" not in c.components:
            return "state_neutral"
        return "state_case"

    if c.cite_type == CitationType.STATUTE:
        if c.jurisdiction == "nd":
            if "section" in c.components:
                return "ndcc"
            return "ndcc_chapter"
        return "usc"

    if c.cite_type == CitationType.CONSTITUTION:
        if c.jurisdiction == "nd":
            return "nd_const"
        if "amendment" in c.components:
            return "us_const_amendment"
        return "us_const_article"

    if c.cite_type == CitationType.REGULATION:
        if c.jurisdiction == "nd":
            return "ndac"
        return "cfr"

    if c.cite_type == CitationType.COURT_RULE:
        if c.jurisdiction == "nd":
            return "nd_court_rule"
        return "federal_rule"

    return c.cite_type.value


# ---------------------------------------------------------------------------
# Search hint generation
# ---------------------------------------------------------------------------

def _search_hint(c: Citation, legacy_type: str) -> str:
    """Build a search-friendly hint string."""
    comp = c.components

    if legacy_type == "nd_case":
        return f"{comp['year']}ND{comp['number']}"

    if legacy_type == "ndcc":
        t = f"{comp['title']}.{comp['title_dec']}" if comp.get("title_dec") else comp["title"]
        ch = f"{comp['chapter']}.{comp['chapter_dec']}" if comp.get("chapter_dec") else comp["chapter"]
        s = f"{comp['section']}.{comp['section_dec']}" if comp.get("section_dec") else comp["section"]
        return f"{t}-{ch}-{s}"

    if legacy_type == "ndcc_chapter":
        t = f"{comp['title']}.{comp['title_dec']}" if comp.get("title_dec") else comp["title"]
        ch = f"{comp['chapter']}.{comp['chapter_dec']}" if comp.get("chapter_dec") else comp["chapter"]
        return f"{t}-{ch}"

    if legacy_type == "nd_const":
        return f"art {comp['article']} sec {comp['section']}"

    if legacy_type == "ndac":
        parts = [comp.get(f"part{i}", "") for i in range(1, 5) if comp.get(f"part{i}")]
        return "-".join(parts)

    if legacy_type in ("usc", "cfr"):
        label = "USC" if legacy_type == "usc" else "CFR"
        return f"{comp['title']} {label} {comp['section']}"

    if legacy_type == "us_supreme_court":
        return f"{comp['volume']} US {comp['page']}"

    if legacy_type in ("us_const_article", "us_const_amendment"):
        if "amendment" in comp:
            return f"amendment {comp['amendment']}"
        hint = f"article {comp['article']}"
        if "section" in comp:
            hint += f" section {comp['section']}"
        return hint

    if legacy_type in ("state_case", "federal_reporter"):
        return f"{comp.get('volume', '')} {comp.get('reporter', '')} {comp.get('page', '')}"

    return c.normalized


# ---------------------------------------------------------------------------
# Primary URL extraction
# ---------------------------------------------------------------------------

def _primary_url(c: Citation) -> str | None:
    """Get the primary web URL from a citation's sources.

    jetcite 2.x could list a "local" source (a file in its since-removed
    reference cache) ahead of the web sources; skip it so an older installed
    jetcite still yields a URL.
    """
    for s in c.sources:
        if s.name != "local":
            return s.url
    return None


# ---------------------------------------------------------------------------
# Convert jetcite Citation -> legacy dict
# ---------------------------------------------------------------------------

def _to_legacy(c: Citation) -> dict:
    """Convert a jetcite Citation to the legacy JSON dict format."""
    legacy_type = _legacy_cite_type(c)

    return {
        "cite_text": c.raw_text.strip(),
        "cite_type": legacy_type,
        "normalized": c.normalized,
        "url": _primary_url(c),
        "search_hint": _search_hint(c, legacy_type),
    }


# ---------------------------------------------------------------------------
# Parallel citation handling
# ---------------------------------------------------------------------------

def _add_parallel_info(entries: list[dict], citations: list[Citation]) -> None:
    """Add the parallel_cite field to legacy entries."""
    norm_to_entry = {e["normalized"]: e for e in entries}

    for cite in citations:
        if not cite.parallel_cites:
            continue
        entry = norm_to_entry.get(cite.normalized)
        if entry is None:
            continue

        entry["parallel_cite"] = cite.parallel_cites[0]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def scan_citations(text: str) -> list[dict]:
    """Scan text for all citations. Returns legacy-format dicts."""
    citations = scan_text(text)

    entries = [_to_legacy(c) for c in citations]
    _add_parallel_info(entries, citations)

    return entries


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Parse legal citations and build source URLs."
    )
    parser.add_argument("--file", "-f", help="Scan a file for all citations")
    parser.add_argument("--json", action="store_true", default=False,
                        help="Output as JSON")
    args = parser.parse_args()

    if args.file:
        path = Path(args.file).expanduser()
        if not path.exists():
            print(f"Error: file not found: {path}", file=sys.stderr)
            sys.exit(1)
        text = path.read_text(encoding="utf-8")
    else:
        text = sys.stdin.read()

    results = scan_citations(text)

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        with_url = sum(1 for r in results if r.get("url"))
        unresolved = len(results) - with_url

        print(f"\nCitation Scan Results")
        print(f"{'=' * 40}")
        print(f"Total: {len(results)} | With URL: {with_url} | Unresolved: {unresolved}")

        by_type: dict[str, list[dict]] = {}
        for r in results:
            by_type.setdefault(r["cite_type"], []).append(r)

        for ctype, cites in sorted(by_type.items()):
            print(f"\n{ctype.upper()} ({len(cites)}):")
            for r in cites:
                status = "url" if r.get("url") else "???"
                print(f"  [{status:3s}] {r['normalized']}")


if __name__ == "__main__":
    main()
