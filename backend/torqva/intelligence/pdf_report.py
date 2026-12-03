"""One small, dependency-free PDF writer shared by the Page 6, 7 and 8 reports.

Text only (Helvetica / Helvetica-Bold, A4, automatic wrapping and pagination) so that a report is a plain, archivable record with no embedded scripts, fonts
or images. It is deliberately not a layout engine: charts stay in the web app, and the JSON/CSV exports remain the machine-readable formats.
"""
from __future__ import annotations

import textwrap
from typing import Any, Dict, Iterable, List, Tuple

PAGE_W, PAGE_H, MARGIN, LEAD = 595, 842, 54, 12.5
Section = Tuple[str, List[str]]


def _esc(text: str) -> str:
    t = text.encode("cp1252", "replace").decode("cp1252")
    return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def flatten(obj: Any, prefix: str = "", depth: int = 3, out: List[str] = None, max_items: int = 60) -> List[str]:
    """JSON-ish value -> readable 'key: value' lines (bounded depth and length)."""
    out = [] if out is None else out
    if len(out) >= 400:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).startswith("_"):
                continue
            if isinstance(v, (dict, list)) and depth > 0:
                out.append(f"{prefix}{k}:")
                flatten(v, prefix + "  ", depth - 1, out)
            else:
                out.append(f"{prefix}{k}: {_short(v)}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:max_items]):
            if isinstance(v, (dict, list)) and depth > 0:
                out.append(f"{prefix}- item {i + 1}:")
                flatten(v, prefix + "    ", depth - 1, out)
            else:
                out.append(f"{prefix}- {_short(v)}")
        if len(obj) > max_items:
            out.append(f"{prefix}... {len(obj) - max_items} more")
    else:
        out.append(f"{prefix}{_short(obj)}")
    return out


def _short(v: Any, n: int = 220) -> str:
    s = "None" if v is None else str(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def render_pdf(title: str, subtitle: str, sections: Iterable[Section], footer: str = "Internal TORQVA engineering record - not an independently certified document") -> bytes:
    """Returns a valid PDF (1.4) as bytes."""
    # layout into pages of (font, size, text) lines
    lines: List[Tuple[str, float, str]] = [("F2", 16, title), ("F1", 9, subtitle), ("F1", 9, "")]
    for heading, body in sections:
        lines.append(("F2", 11, heading))
        for raw in body:
            indent = len(raw) - len(raw.lstrip(" "))
            for j, w in enumerate(textwrap.wrap(raw.strip(), width=max(20, 98 - indent)) or [""]):
                lines.append(("F1", 9, " " * indent + ("" if j == 0 else "  ") + w))
        lines.append(("F1", 9, ""))
    per_page = int((PAGE_H - 2 * MARGIN) // LEAD) - 1
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)] or [[]]
    objs: List[bytes] = []

    def add(b: bytes) -> int:
        objs.append(b)
        return len(objs)

    add(b"<< /Type /Catalog /Pages 2 0 R >>")                                               # 1
    kids_ph = len(objs) + 1
    add(b"")                                                                                 # 2 (filled below)
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")      # 3 F1
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")  # 4 F2
    page_ids = []
    for n, pg in enumerate(pages, 1):
        parts = ["BT"]
        y = PAGE_H - MARGIN
        for font, size, text in pg:
            parts.append(f"/{font} {size} Tf 1 0 0 1 {MARGIN} {y:.1f} Tm ({_esc(text)}) Tj")
            y -= LEAD + (3 if size > 10 else 0)
        parts.append("ET")
        parts.append(f"BT /F1 8 Tf 1 0 0 1 {MARGIN} 30 Tm ({_esc(footer)}  -  page {n} of {len(pages)}) Tj ET")
        stream = "\n".join(parts).encode("latin-1", "replace")
        cid = add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
        pid = add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {cid} 0 R >>".encode())
        page_ids.append(pid)
    objs[kids_ph - 1] = f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in page_ids)}] /Count {len(page_ids)} >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def pdf_response(filename: str, pdf: bytes) -> Dict[str, Any]:
    import base64
    return {"format": "pdf", "filename": filename, "pdf_base64": base64.b64encode(pdf).decode("ascii"), "bytes": len(pdf)}
