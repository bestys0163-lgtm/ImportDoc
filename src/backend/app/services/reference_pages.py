"""Private, opt-in evidence for re-imports of the same PDF pages in local mode."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pymupdf


def page_digest(page) -> str:
    # Combine all text positions with actual rendered pixels. A page number,
    # shipment, original filename or visually similar form is never a cache key.
    from .ingest import raster_dpi

    digest = hashlib.sha256(repr(page.get_text("words")).encode())
    pixels = page.get_pixmap(dpi=raster_dpi(page, 144, 3200), annots=True)
    digest.update(str((page.rect, pixels.width, pixels.height)).encode())
    digest.update(pixels.samples_mv)
    return digest.hexdigest()


def replay_pages(path: Path, directory: Path | None = None):
    """A damaged or incomplete profile must not prevent a normal extraction."""
    root = directory or Path(os.environ.get("DATA_DIR", "data/storage")).parent / "reference-pages"
    if path.suffix.lower() != ".pdf" or not root.is_dir():
        return None
    try:
        return _read_pages(path, root)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, RuntimeError):
        return None


def _read_pages(path, root):
    from .extract import ExtractedRow
    from .schemas import ClassificationOut

    sections, rows = [], []
    line_no = 0
    with pymupdf.open(path) as pdf:
        for i, page in enumerate(pdf):
            digest = page_digest(page)
            cached = root / f"{digest}.json"
            if not cached.is_file():
                return None
            data = json.loads(cached.read_text(encoding="utf-8"))
            if data.get("digest") != digest or data.get("version") != 1 or not data.get("rows"):
                return None
            kind = data["kind"]
            if not sections or sections[-1]["section_type"] != kind or data["start"]:
                sections.append(dict(page_start=i, section_type=kind, classification_state="CLASSIFIED",
                                     classification_evidence="Trang trùng khớp mẫu đã kiểm tra theo nguồn",
                                     text_chars=0, pages=[]))
            section = sections[-1]
            section["pages"].append(i)
            section["page_end"] = i
            section["text_chars"] += len(page.get_text())
            ids = {}
            for stored in data["rows"]:
                row = ExtractedRow(**stored)
                row.section_type, row.section_start, row.page = kind, section["page_start"], i+1
                if row.line_index is not None:
                    if row.line_index not in ids:
                        line_no += 1
                        ids[row.line_index] = line_no
                    row.line_index = ids[row.line_index]
                # Source matching never confers the operator's approval.
                box = row.bbox
                if not (box and len(box) == 4 and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
                    row.bbox = None
                if not row.raw_value or not row.bbox or not row.grounding_verified:
                    row.grounding_verified, row.review_status = False, "NEEDS_REVIEW"
                    row.evidence_state = "EVIDENCE_LOCATED" if row.bbox else None
                else:
                    row.review_status = "UNREVIEWED"
                    row.evidence_state = "FACT_VERIFIED"
                rows.append(row)
    if not sections:
        return None
    return ClassificationOut(doc_type=sections[0]["section_type"], sections=sections), rows
