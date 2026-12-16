from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pymupdf

from .constants import IMAGE_EXT
from .ingest import raster_dpi
from .llm import PageWordIndex


@dataclass(frozen=True)
class Word:
    text: str
    box: tuple[float, float, float, float]
    confidence: float | None = None

    @property
    def x(self) -> float:
        return (self.box[0] + self.box[2]) / 2

    @property
    def y(self) -> float:
        return (self.box[1] + self.box[3]) / 2


def bounds(words: list[Word]) -> list[float]:
    return [min(w.box[0] for w in words), min(w.box[1] for w in words),
            max(w.box[2] for w in words), max(w.box[3] for w in words)]


def visual_rows(words: tuple[Word, ...] | list[Word]) -> list[list[Word]]:
    rows: list[list[Word]] = []
    for word in sorted(words, key=lambda word: word.y):
        if rows and abs(rows[-1][0].y - word.y) <= max(0.003, min(0.006, (word.box[3] - word.box[1]) * 0.5)):
            rows[-1].append(word)
        else:
            rows.append([word])
    return [sorted(row, key=lambda word: word.x) for row in rows]


@lru_cache(maxsize=64)
def _page_words(path: Path, mtime: int, page_index: int, allow_ocr: bool) -> tuple[Word, ...]:
    try:
        with pymupdf.open(path) as pdf:
            page = pdf[page_index]
            width, height = page.rect.width, page.rect.height
            # MuPDF returns unrotated text coordinates. OCR and the browser use
            # the displayed page. Align them before reconstructing columns.
            rotation = page.rotation_matrix
            native = tuple(Word(word[4], (rect.x0 / width, rect.y0 / height, rect.x1 / width, rect.y1 / height))
                           for word in page.get_text("words", sort=True)
                           for rect in [pymupdf.Rect(word[:4]) * rotation])
            if not allow_ocr or (len(native) >= 30 and not page.get_images()) or not shutil.which("tesseract"):
                return native
            pixels = page.get_pixmap(dpi=raster_dpi(page, 265, 3100), colorspace=pymupdf.csGRAY)
            completed = subprocess.run(
                ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11", "tsv"],
                input=pixels.tobytes("png"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=18, check=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            )
            scanned = []
            for row in csv.DictReader(io.StringIO(completed.stdout.decode("utf-8", errors="replace")),
                                      delimiter="\t", quoting=csv.QUOTE_NONE):
                text = (row.get("text") or "").strip()
                if not text:
                    continue
                x, y, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
                confidence = float(row["conf"])
                if confidence < 0:
                    continue
                scanned.append(Word(text, (x / pixels.width, y / pixels.height, (x + w) / pixels.width,
                                           (y + h) / pixels.height), confidence / 100))
            return tuple(scanned) if len(scanned) > len(native) else native
    except (OSError, ValueError, RuntimeError, IndexError, subprocess.SubprocessError):
        return locals().get("native", ())


def page_words(path: Path, page_index: int, *, allow_ocr: bool = True) -> tuple[Word, ...]:
    if path.suffix.lower() not in IMAGE_EXT | {".pdf"}:
        return ()
    try:
        return _page_words(path, path.stat().st_mtime_ns, page_index, allow_ocr)
    except OSError:
        return ()


def read_scan_region(path: Path, index: int, box, *, single=False) -> tuple[Word, ...]:
    """Re-read a small, labelled part of a scan without rasterising the full page again."""
    if not shutil.which("tesseract"):
        return ()
    try:
        with pymupdf.open(path) as pdf:
            page = pdf[index]
            width, height = page.rect.width, page.rect.height
            rect = pymupdf.Rect(box[0]*width, box[1]*height, box[2]*width, box[3]*height) & page.rect
            if rect.is_empty:
                return ()
            dpi = min(raster_dpi(page, 600, 4500), int(2200 * 72 / max(rect.width, rect.height)))
            if dpi < 1:
                return ()
            pixels = page.get_pixmap(dpi=dpi, clip=rect, colorspace=pymupdf.csGRAY)
        output = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7" if single else "6", "tsv"],
            input=pixels.tobytes("png"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, check=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        words = []
        for row in csv.DictReader(io.StringIO(output.stdout.decode("utf-8", "replace")),
                                  delimiter="\t", quoting=csv.QUOTE_NONE):
            text = (row.get("text") or "").strip()
            if text:
                x, y, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
                x, y = pixels.x + x, pixels.y + y
                sx, sy = 72 / (width * dpi), 72 / (height * dpi)
                words.append(Word(text, (x*sx, y*sy, min(1, (x+w)*sx), min(1, (y+h)*sy)),
                                  float(row["conf"]) / 100))
        return tuple(words)
    except (OSError, ValueError, RuntimeError, IndexError, subprocess.SubprocessError):
        return ()


def read_numeric_cell(path: Path, page_index: int, box: tuple[float, float, float, float]) -> Word | None:
    if not shutil.which("tesseract"):
        return None
    try:
        return _numeric_cell(path, path.stat().st_mtime_ns, page_index, box)
    except (OSError, RuntimeError, ValueError, IndexError, subprocess.SubprocessError):
        return None


@lru_cache(maxsize=512)
def _numeric_cell(path: Path, mtime: int, page_index: int, box: tuple[float, float, float, float]) -> Word | None:
    with pymupdf.open(path) as pdf:
        page = pdf[page_index]
        width, height = page.rect.width, page.rect.height
        rect = pymupdf.Rect(box[0] * width, box[1] * height, box[2] * width, box[3] * height)
        image = page.get_pixmap(dpi=550, clip=rect, colorspace=pymupdf.csGRAY).tobytes("png")
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7",
         "-c", "tessedit_char_whitelist=0123456789.,/", "tsv"],
        input=image, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=4, check=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    words = [row for row in csv.DictReader(io.StringIO(result.stdout.decode()), delimiter="\t") if row.get("text")]
    if len(words) != 1:
        return None
    return Word(words[0]["text"], box, float(words[0]["conf"]) / 100)


def _word_index(words: list[Word]) -> PageWordIndex:
    return PageWordIndex([
        {"text": w.text, "x0": w.box[0], "top": w.box[1], "x1": w.box[2], "bottom": w.box[3]} for w in words
    ])


PARTY_HEADINGS = {
    "shipper": ("SHIPPER",),
    "consignee": ("CONSIGNEE",),
    "notify": ("NOTIFY", "PARTY"),
}


def _party_columns(words: tuple[Word, ...]) -> dict[str, list[Word]]:
    rows = visual_rows(words)
    headings: dict[str, list[Word]] = {}
    for row in rows:
        tokens = [word.text.upper().rstrip(":") for word in row]
        for role, title in PARTY_HEADINGS.items():
            if role in headings:
                continue
            for index, token in enumerate(tokens):
                if token != title[0] or tuple(tokens[index:index + len(title)]) != title:
                    continue
                if index and (tokens[index - 1] == "ALSO" or row[index].box[0] - row[index - 1].box[2] < 0.018):
                    continue
                headings[role] = row[index:index + len(title)]
                break
    blocks = {}
    for role, heading in headings.items():
        x, y = heading[0].box[:2]
        left = max(0, x - 0.014)
        right = min((other[0].box[0] - 0.005 for other in headings.values()
                     if abs(other[0].box[1] - y) < 0.02 and other[0].box[0] > x + 0.04), default=1)
        stops = [other[0].box[1] for other in headings.values()
                 if left <= other[0].box[0] < right and other[0].box[1] > y + 0.025]
        bottom = min([y + 0.16, *stops])
        blocks[role] = [word for row in rows for word in row if left <= word.x < right and y < word.y < bottom]
    return blocks


def _compact_bbox(value: str, words: list[Word]) -> list[float] | None:
    # Wraps, punctuation and column spacing can vary between OCR and extraction.
    compact = lambda text: re.sub(r"[\W_]+", "", text.casefold())
    needle = compact(value)
    if len(needle) < 4:
        return None
    tokens = [compact(word.text) for word in words]
    matches = []
    for start, token in enumerate(tokens):
        if not token or not needle.startswith(token):
            continue
        text = token
        end = start + 1
        while end < len(tokens) and text != needle and needle.startswith(text):
            text += tokens[end]
            end += 1
        if text == needle:
            matches.append(bounds(words[start:end]))
    return matches[0] if len(matches) == 1 else None


def party_field_boxes(fields, words: tuple[Word, ...]) -> dict[int, list[float]]:
    columns = _party_columns(words)
    found = {}
    for field in fields:
        pieces = field.field_key.split(".")
        if len(pieces) < 2 or pieces[0] != "party" or not field.raw_value:
            continue
        column = columns.get(pieces[1])
        if not column:
            continue
        if len(pieces) == 3 and pieces[2] == "country_code":
            values = {"VN": ("VIET NAM", "VIETNAM"), "US": ("UNITED STATES", "USA")}.get(field.raw_value.upper(), ())
            box = next((box for value in values if (box := _compact_bbox(value, column))), None)
        else:
            box = _compact_bbox(field.raw_value, column)
        if box is not None:
            found[id(field)] = box
    return found


def recover_volume_units(fields, words: tuple[Word, ...]) -> None:
    """Recover only units printed with the exact volume on the same visual row."""
    pattern = re.compile(r"([0-9][0-9.,]*)\s*(CBM|M3|M\u00b3)?", re.I)
    lines = visual_rows(words)
    for field in fields:
        if field.field_key not in {"transport.volume_cbm", "line.volume"} or field.unit:
            continue
        value = pattern.fullmatch((field.raw_value or "").strip())
        if value is None:
            continue
        matches = []
        for line in lines:
            for index, word in enumerate(line):
                printed = pattern.fullmatch(word.text.strip())
                if printed is None or printed[1] != value[1]:
                    continue
                unit = printed[2]
                evidence = [word]
                if not unit and index + 1 < len(line):
                    following = line[index + 1]
                    if 0 <= following.box[0] - word.box[2] <= 0.02:
                        unit = following.text.strip()
                        evidence.append(following)
                if (unit or "").upper() not in {"CBM", "M3", "M\u00b3"}:
                    continue
                if any(w.confidence is not None and w.confidence < 0.80 for w in evidence):
                    continue
                matches.append(evidence)
        if len(matches) == 1:
            field.unit = "m\u00b3"


def position_fields(fields, words: tuple[Word, ...]) -> None:
    if not words:
        return
    recover_volume_units(fields, words)
    ordered = [word for line in visual_rows(words) for word in line]
    page_index = _word_index(ordered)
    party_boxes = party_field_boxes(fields, words)
    by_line = {}
    for field in fields:
        if field.line_index is not None:
            by_line.setdefault(field.line_index, []).append(field)
    anchors = {}
    for line, fields_in_line in by_line.items():
        positions = []
        for key in ("line.order_no", "line.bundle_no", "line.sku", "line.amount", "line.quantity", "line.no"):
            identity = next((f.raw_value for f in fields_in_line if f.field_key == key and f.raw_value), None)
            anchor = page_index.locate(identity, unique=True)
            if anchor:
                middle = (anchor[1] + anchor[3]) / 2
                if not positions or abs(middle - positions[0]) < 0.026:
                    positions.append(middle)
        if positions:
            low, high = min(positions) - 0.01, max(positions) + 0.01
            anchors[line] = _word_index([word for word in ordered if low <= word.y <= high])
    for field in fields:
        box = party_boxes.get(id(field)) or anchors.get(field.line_index, page_index).locate(field.raw_value, unique=True)
        if box is not None:
            field.bbox = box
