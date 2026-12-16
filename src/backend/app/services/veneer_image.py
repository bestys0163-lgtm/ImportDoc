"""Read scanned veneer schedules by removing the rules around each cell."""
from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
from dataclasses import replace
from decimal import Decimal

from PIL import Image, ImageOps

from .lumber_bundles import BundleCell

_SPEC = r"(?:\d{2,5}|\(\d{2,5}(?:\+\d{2,5})+\))[*x×]\d{2,5}[*x×]\d+(?:\.\d+)?"


def looks_like_veneer(text):
    return bool(re.search(r"\(\s*m\s*[2²]\s*\)|材积|平方米",text,re.I)
                and len(re.findall(_SPEC,text,re.I)) >= 4)


def _centers(indices):
    groups = []
    for idx in indices:
        if not groups or idx>groups[-1][-1]+2:
            groups.append([])
        groups[-1].append(idx)
    return [g[len(g)//2] for g in groups]


def _grid(image):
    w,h = image.size
    gray = image.point(lambda tone: 255 if tone<241 else 0)
    xs = _centers(x for x in range(w) if gray.crop((x,0,x+1,h)).histogram()[255] >= h*.70)
    if len(xs) not in {5,6} or xs[-1]-xs[0] < w*.60:
        return [], []
    left, first = xs[:2]
    ys = _centers(y for y in range(h) if gray.crop((left,y,first,y+1)).histogram()[255] >= (first-left)*.46)
    if len(xs)==5:
        # Some tables have an open right edge. Use the ends of their horizontal rules.
        checked = ys[1::2]
        edges = [x for x in range(xs[-1]+1,w) if sum(bool(gray.getpixel((x,y))) for y in checked) >= len(checked)*.48]
        if not checked or not edges or max(edges)-xs[-1] < w*.08:
            return [], []
        xs.append(max(edges))
    if len(ys)>=7 and h-ys[-1] >= 15:
        ys.append(h-2)
    return xs,ys


def _read_column(im, left, right, pairs, alphabet):
    # Scale cells together and retain a mapping back to each original row.
    factor = 2
    width = (right-left)*factor+24
    canvas = Image.new("L", (width, sum((b-a)*factor+28 for a,b in pairs)), 255)
    bands = []
    y = 0
    for top,bottom in pairs:
        region = im.crop((left+2,top+2,right-2,bottom-2))
        region = ImageOps.autocontrast(region).resize((region.width*factor,region.height*factor),Image.Resampling.LANCZOS)
        canvas.paste(region,(12,y+14))
        bands.append((y+14,(y+14+region.height),top,bottom))
        y += (bottom-top)*factor+28
    buf = io.BytesIO()
    canvas.save(buf,"PNG")
    result = subprocess.run(
        ["tesseract","stdin","stdout","-l","eng","--psm","6","-c",f"tessedit_char_whitelist={alphabet}","tsv"],
        input=buf.getvalue(),capture_output=True,timeout=9,check=True,env={**os.environ,"OMP_THREAD_LIMIT":"1"})
    output = [{} for _ in bands]
    for cell in csv.DictReader(io.StringIO(result.stdout.decode("utf-8","replace")),delimiter="\t",quoting=csv.QUOTE_NONE):
        if not (text := cell.get("text","").strip()):
            continue
        position = int(cell["top"])+int(cell["height"])/2
        for i,(start,end,top,bottom) in enumerate(bands):
            if start<=position<=end:
                key = tuple(cell[f] for f in ("block_num","par_num","line_num"))
                output[i].setdefault(key,[]).append((text,float(cell["conf"])/100))
                break
    return [[("".join(t for t,_ in tokens), min(c for _,c in tokens)) for tokens in group.values()] for group in output]


def _read_bundle_id(image, left, right, top, bottom):
    region = image.crop((left+4,top+3,right-4,bottom-3))
    region = ImageOps.autocontrast(region).point(lambda shade: 0 if shade<145 else 255)
    ink = ImageOps.invert(region).getbbox()
    if not ink:
        return []
    region = region.crop(ink)
    region = ImageOps.expand(region.resize((region.width*3,region.height*3)),border=14,fill=255)
    buf = io.BytesIO()
    region.save(buf,"PNG")
    result = subprocess.run(
        ["tesseract","stdin","stdout","-l","eng","--psm","10","-c","tessedit_char_whitelist=0123456789","tsv"],
        input=buf.getvalue(),capture_output=True,timeout=3,check=True,env={**os.environ,"OMP_THREAD_LIMIT":"1"})
    return [(row["text"].strip(),float(row["conf"])/100) for row in
            csv.DictReader(io.StringIO(result.stdout.decode("utf-8","replace")),delimiter="\t")
            if re.fullmatch(r"\d{1,4}",row.get("text","").strip())]


def read_veneer_image(path, text):
    if not looks_like_veneer(text) or not shutil.which("tesseract"):
        return []
    try:
        with Image.open(path) as picture:
            image = ImageOps.exif_transpose(picture).convert("L")
            image.thumbnail((1350,1800), Image.Resampling.LANCZOS)
        xs,ys = _grid(image)
        if len(ys)<7 or len(ys)>100 or not xs:
            return []
        pairs = [(a,b) for a,b in zip(ys,ys[1:]) if 10<=b-a<=200][1:]
        # The first band is the printed table header.
        alphabets = ["0123456789","0123456789()+.*xX","ABCDEFGHIJKLMNOPQRSTUVWXYZ","0123456789","0123456789."]
        columns = [_read_column(image,a,b,pairs,alphabet) for a,b,alphabet in zip(
            xs,xs[1:],alphabets)]
        # Two separate printed area/grade cells inside one OCR band indicate a broken horizontal rule.
        bands = []
        for idx,(top,bottom) in enumerate(pairs):
            if all(len(columns[col][idx])==2 for col in (1,2,3,4)):
                middle = (top+bottom)//2
                bands.extend([(top,middle),(middle,bottom)])
            else:
                bands.append((top,bottom))
        if bands!=pairs:
            columns = [_read_column(image,a,b,bands,alphabet) for a,b,alphabet in zip(xs,xs[1:],alphabets)]
        reads = 0
        for idx,(top,bottom) in enumerate(bands[:-1]):
            number = columns[0][idx]
            if (len(number)==1 and number[0][1] >= .88) or not columns[1][idx] or reads>=10:
                continue
            reads += 1
            reread = _read_bundle_id(image,xs[0],xs[1],top,bottom)
            if len(reread)==1 and (not number or reread[0][1] > number[0][1]):
                columns[0][idx] = reread
        return _fields(xs,bands,image.size,columns)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return []


def _fields(xs,pairs,size,columns):
    output = []
    pieces_pattern, area_pattern = r"\d{1,7}", r"\d{1,7}\.\d{2,5}"
    width,height = size
    index = 0
    bundle_bands = {}
    for band, (top,bottom) in enumerate(pairs):
        ids,specs,grades,pieces,areas = [col[band] for col in columns]

        def add(field, pair, col, line=None, *, review=False):
            value, confidence = pair
            box = [xs[col]/width,top/height,xs[col+1]/width,bottom/height]
            output.append(BundleCell(field,value,box, min(.75,confidence) if review else confidence, line,
                                     locale="period_decimal"))

        if len(ids)>1 and len(ids)==len(specs)==len(grades)==len(pieces)==len(areas):
            for part,pairs_for_row in enumerate(zip(ids,specs,grades,pieces,areas)):
                ident,spec,grade,count,area = pairs_for_row
                if not (re.fullmatch(r"\d{1,4}",ident[0]) and re.fullmatch(_SPEC,spec[0],re.I)
                        and re.fullmatch(pieces_pattern,count[0]) and re.fullmatch(area_pattern,area[0])):
                    continue
                index+=1
                for col,(key,value) in enumerate(zip(
                        ("line.bundle_no","line.spec","line.bundle_quality","line.bundle_pieces","line.quantity"),
                        pairs_for_row)):
                    add(key,value,col,index,review=True)
            continue
        if not any(re.fullmatch(_SPEC,s,re.I) for s,_ in specs):
            if (band == len(pairs)-1 and output and not specs and len(pieces)==len(areas)==1 and
                    re.fullmatch(pieces_pattern,pieces[0][0]) and re.fullmatch(area_pattern,areas[0][0])):
                add("packing.total_pieces",pieces[0],3)
                add("transport.goods_quantity",areas[0],4)
            continue
        bundle = ids[0] if len(ids)==1 and re.fullmatch(r"\d{1,4}",ids[0][0]) else None
        if bundle:
            bundle_bands.setdefault(bundle[0],set()).add(band)
        # A missing component can shift rows. Keep its cells at bundle scope for manual review.
        valid_pairing = len(specs)==len(pieces) and all(re.fullmatch(_SPEC,s,re.I) for s,_ in specs) and all(
            re.fullmatch(pieces_pattern,p) for p,_ in pieces)
        if valid_pairing:
            for k,(spec,count) in enumerate(zip(specs,pieces)):
                index+=1
                if bundle:
                    add("line.bundle_no",bundle,0,index)
                add("line.spec",spec,1,index)
                add("line.bundle_pieces",count,3,index)
                if k==0 and len(areas)==1 and re.fullmatch(area_pattern,areas[0][0]):
                    # Area is printed once for the whole bundle.
                    add("line.quantity",areas[0],4,index)
                if len(grades)==1 and re.fullmatch(r"[A-Z]{1,4}",grades[0][0]):
                    add("line.bundle_quality",grades[0],2,index)
        else:
            index+=1
            if bundle:
                add("line.bundle_no",bundle,0,index,review=True)
            add("line.components",(" / ".join(s for s,_ in specs),.70),1,index,review=True)
            if len(areas)==1 and re.fullmatch(area_pattern,areas[0][0]):
                add("line.quantity",areas[0],4,index,review=True)
    if index<4:
        return []
    piece_total = next((Decimal(c.text) for c in output if c.key=="packing.total_pieces"),None)
    read_pieces = sum(Decimal(c.text) for c in output if c.key=="line.bundle_pieces")
    area_total = next((Decimal(c.text) for c in output if c.key=="transport.goods_quantity"),None)
    read_area = sum(Decimal(c.text) for c in output if c.key=="line.quantity")
    for i,cell in enumerate(output):
        if ((cell.key=="line.bundle_no" and len(bundle_bands.get(cell.text,()))>1)
                or (cell.key=="packing.total_pieces" and piece_total!=read_pieces)
                or (cell.key=="transport.goods_quantity" and area_total!=read_area)):
            output[i] = replace(cell,confidence=min(.75,cell.confidence))
    return output
