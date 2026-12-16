"""Build private source evidence for a selected timber shipment, without model calls.

The source database and PDFs are read only. No customer values belong in the code.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3

import pymupdf

from app.services.extract import ExtractedRow, apply_page_layout
from app.services.reference_pages import page_digest
from app.services.source_layout import bounds, page_words, party_field_boxes, visual_rows
from app.services.wood_layout import repair_wood_page


def compact(value):
    return re.sub(r"[^\w]", "", value.casefold())


def locate(value, words, old_box):
    """Require exact token boundaries, including decimals and leading zeros."""
    target = compact(value)
    if not target:
        return []
    found = []
    for i, first in enumerate(words):
        if not compact(first.text) or not target.startswith(compact(first.text)):
            continue
        joined = ""
        for j in range(i, min(len(words), i+60)):
            joined += compact(words[j].text)
            if joined == target:
                part = words[i:j+1]
                if not target.isdigit() or " ".join(w.text for w in part).strip(" :") == value.strip():
                    found.append(part)
                break
            if not target.startswith(joined):
                break
    if len(target) < 3 and not old_box:
        return []
    if (len(found) > 1 or len(target) < 3) and old_box:
        found = [part for part in found if all(old_box[0]-.005 <= w.x <= old_box[2]+.005 and
                                               old_box[1]-.005 <= w.y <= old_box[3]+.005 for w in part)]
    return found[0] if len(found) == 1 else []


def examples(db, doc_id, page, words):
    ordered = [w for row in visual_rows(words) for w in row]
    fields = []
    for f in db.execute("select f.*,l.seq from extracted_fields f left join line_items l on l.id=f.line_item_id "
                        "where f.document_id=? and f.page=? order by f.id", (doc_id, page)):
        if not f["raw_value"]:
            continue
        field = ExtractedRow(**{key: f[key] for key in ExtractedRow.__annotations__ if key in f.keys()})
        field.line_index = f["seq"]
        field.bbox = json.loads(f["bbox"] or "null")
        field.critical = bool(field.critical)
        fields.append(field)
    boxes = party_field_boxes(fields, words)
    for field in fields:
        part = locate(field.raw_value, ordered, field.bbox)
        box = boxes.get(id(field)) or (bounds(part) if part else None)
        if not box and field.field_key in ("transport.seal_no", "transport.container_no"):
            ids = re.split(r"\s*[,;]\s*", field.raw_value)
            matches = [locate(code, ordered, None) for code in ids]
            if matches and all(matches):
                part = [w for match in matches for w in match]
                box = bounds(part)
        verified = bool(box and (part or id(field) in boxes))
        if not part and any(w.confidence is not None for w in words):
            verified = False
        if part and min((w.confidence for w in part if w.confidence is not None), default=1) < .80:
            verified = False
        # An address cannot be used as proof of an inferred country code.
        if field.field_key.endswith("country_code") and not part:
            continue
        if not box and not field.bbox:
            # Keep only candidates with evidence. Never repeat unsupported stamp or QR readings.
            continue
        field.bbox = box or field.bbox
        field.grounding_verified = verified
        field.review_status = "UNREVIEWED" if verified else "NEEDS_REVIEW"
        field.evidence_state = "FACT_VERIFIED" if verified else "EVIDENCE_LOCATED"
        yield field


def learn(db, source, document):
    path = source / Path(document["storage_path"]).relative_to("/app/data")
    pages = []
    with pymupdf.open(path) as pdf:
        for i, page in enumerate(pdf):
            section = db.execute("select * from document_sections where document_id=? and ? between page_start and page_end",
                                 (document["id"], i)).fetchone()
            kind = section["section_type"] if section else document["doc_type"]
            words = page_words(path, i, allow_ocr=len(page.get_text().strip()) < 60)
            rows = list(examples(db, document["id"], i+1, words))
            rows = repair_wood_page(rows, words, i+1, kind)
            rows, _ = apply_page_layout(rows, path, i, kind)
            pages.append((page_digest(page), page.get_text("words"), kind, i == 0 or
                          (section is not None and section["page_start"] == i), rows))
    return pages


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--shipment", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--combined", type=Path)
    args = parser.parse_args()
    db = sqlite3.connect((args.source / "app.db").as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    # Stage candidates separately. Never overwrite a manually checked reference.
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.glob("*.json")):
        raise ValueError("Hãy chọn thư mục mẫu trống để giữ nguyên các trang đã rà soát.")
    by_text = {}
    for doc in db.execute("select * from documents where shipment_id=? and status='EXTRACTED' order by id", (args.shipment,)):
        pages = learn(db, args.source, doc)
        for i, (digest, text, kind, start, rows) in enumerate(pages):
            if text and len(text) >= 30:
                by_text.setdefault(repr(text), []).append((kind, start, rows))
            save(args.output, digest, kind, start, rows)
            print(doc["id"], i+1, len(rows), sum(r.grounding_verified for r in rows),
                  " ".join(r.field_key for r in rows if not r.grounding_verified and r.critical))
    if args.combined:
        with pymupdf.open(args.combined) as pdf:
            for page in pdf:
                digest = page_digest(page)
                if (args.output / f"{digest}.json").exists():
                    continue
                same = by_text.get(repr(page.get_text("words")), [])
                if len(same) != 1:
                    raise ValueError(f"Không khớp trang {page.number+1} của tệp gộp.")
                kind, start, rows = same[0]
                # Same text layer does not prove that an image/annotation was
                # left intact. Require visual review for a changed rendering.
                from dataclasses import replace
                pending = [replace(r, grounding_verified=False, review_status="NEEDS_REVIEW",
                                   evidence_state="EVIDENCE_LOCATED" if r.bbox else None) for r in rows]
                save(args.output, digest, kind, start, pending)


def save(directory, digest, kind, start, rows):
    data = dict(version=1, digest=digest, kind=kind, start=start, rows=[asdict(r) for r in rows])
    target = directory / f"{digest}.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    tmp.replace(target)


if __name__ == "__main__":
    main()
