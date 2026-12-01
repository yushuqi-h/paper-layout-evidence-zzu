#!/usr/bin/env python3
"""Evidence-first layout extraction, with conservative two-column order inference."""
import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from statistics import median

KEYS = ("x0", "top", "x1", "bottom")
CID = re.compile(r"\(cid:\d+\)|\ufffd|[\ue000-\uf8ff]")
CAPTION = re.compile(r"^(?:(?:Fig(?:ure)?\.?|Table|Scheme)\s*[A-Z]?\d+(?:[.-]\d+)*[a-z]?(?!\w)|[图表]\s*[A-Z]?\d+(?:[.-]\d+)*)", re.I)
TABLE_CAPTION = re.compile(r"^(?:Table\s*[A-Z]?\d|表\s*[A-Z]?\d)", re.I)
NUMBER_CELL = re.compile(r"^[<>≤≥≈~−+–-]?\s*\d+(?:[.,]\d+)?(?:\s*(?:%|±\s*\d+(?:[.,]\d+)?))?(?:\s*[a-zA-Zμµ]+)?$")
MAJOR = re.compile(r"^(abstract|references|bibliography|acknowledg(?:e)?ments|摘要|参考文献|致谢)[.:：]?(?:\s+|$)", re.I)
SECTION = re.compile(r"^\d+(?:\.\d+)*(?:[.)])?\s+[^\d\W]", re.UNICODE)
FOOTNUM = re.compile(r"^(?:[–—-]\s*)?(\d{1,5})(?:\s*[–—-])?$")
MATH = re.compile(r"[=∑∫√≤≥±−×÷≈∞∏∂∇α-ωΑ-Ω²³₀-₉]")


def box(items):
    b = items[0]["bbox"]
    x0, top, x1, bottom = b
    for item in items[1:]:
        a, c, d, e = item["bbox"]
        x0, top, x1, bottom = min(x0, a), min(top, c), max(x1, d), max(bottom, e)
    return [x0, top, x1, bottom]


def coords(value):
    return [round(float(value[k]), 2) for k in KEYS]


def center(b):
    return (b[1] + b[3]) / 2


def within(w, b):
    x = (w[0] + w[2]) / 2
    y = center(w)
    return b[0] <= x < b[2] and b[1] <= y < b[3]


def word_record(w):
    glyphs = [{"t": c["text"], "bbox": coords(c), "size": round(c["size"], 2),
               "font": c["fontname"]} for c in w.get("chars", [])]
    return {"text": w["text"], "bbox": coords(w), "glyphs": glyphs}


def make_line(words):
    glyphs = [g for w in words for g in w["glyphs"]]
    size = median(g["size"] for g in glyphs) if glyphs else 10
    weight = sum(any(x in g["font"].lower() for x in ("bold", "demi", "black")) for g in glyphs)
    text = ""
    last = None
    for w in words:
        if last:
            gap = w["bbox"][0] - last["bbox"][2]
            if gap > max(0.8, size * 0.12):
                text += " "
        text += w["text"]
        last = w
    flags = []
    mixed = glyphs and (max(g["size"] for g in glyphs) - min(g["size"] for g in glyphs) > max(1.0, size * .15))
    if mixed:
        flags.append("mixed_glyph_sizes")
    if MATH.search(text):
        flags.append("symbol_or_formula_candidate")
    if CID.search(text):
        flags.append("unmapped_glyph")
    result = {"kind": "line", "text": text, "bbox": box(words), "font_size": size,
              "bold": bool(glyphs and weight / len(glyphs) >= .60), "flags": flags,
              "words": [{"text": w["text"], "bbox": w["bbox"]} for w in words]}
    if flags:
        result["glyphs"] = glyphs
    return result


def word_bands(words):
    bands = []
    for w in sorted(words, key=lambda it: (center(it["bbox"]), it["bbox"][0])):
        b = w["bbox"]
        yc = center(b)
        hits = []
        for band in reversed(bands[-7:]):
            bb = band[0]["bbox"]
            overlap = min(bb[3], b[3]) - max(bb[1], b[1])
            h = max(1, min(b[3] - b[1], bb[3] - bb[1]))
            if abs(yc - center(bb)) <= max(1.6, h * .33) or overlap >= h * .62 and abs(b[3] - bb[3]) <= 2:
                hits.append((abs(yc - center(bb)), band))
        if hits:
            min(hits, key=lambda h: h[0])[1].append(w)
        else:
            bands.append([w])
    return [sorted(row, key=lambda a: (a["bbox"][0], a["bbox"][1]))
            for row in sorted(bands, key=lambda row: median(center(w["bbox"]) for w in row))]


def make_lines(words, review_gutters=(), *, bands=None):
    out = []
    for row in word_bands(words) if bands is None else bands:
        groups = []
        for w in row:
            prev = groups[-1][-1] if groups else None
            x0, t, _, b = w["bbox"]
            if prev is None:
                groups.append([])
            else:
                prev_end = prev["bbox"][2]
                gap = x0 - prev_end
                big_gap = gap > max(17, 1.9 * (b - t))
                verified_cut = gap > max(6, .65 * (b - t)) and any(prev_end + .5 < g < x0 - .5 for g in review_gutters)
                if big_gap or verified_cut:
                    groups.append([])
            groups[-1].append(w)
        out.extend(make_line(g) for g in groups)
    return sorted(out, key=lambda l: (center(l["bbox"]), l["bbox"][0]))


def auto_gutter(lines, frame):
    x0, top, x1, bottom = frame
    w, h = x1 - x0, bottom - top
    lines = [l for l in lines if len(l["text"]) >= 5 and l["bbox"][2] - l["bbox"][0] >= w * .048
             and top + h * .07 <= center(l["bbox"]) <= bottom - h * .07]
    if len(lines) < 8:
        return [], None
    candidates = []
    for pct in range(28, 73):
        g = x0 + w * pct / 100
        left, right, spans = [], [], []
        for line in lines:
            a, _, b, _ = line["bbox"]
            if b <= g + 1:
                left.append(line)
            elif a >= g - 1:
                right.append(line)
            else:
                spans.append(line)
        if min(len(left), len(right)) < 4:
            continue
        starts = sorted(l["bbox"][0] for l in right)
        tol = max(3, w * .008) * 2
        first, align = 0, 0
        for j, x in enumerate(starts):
            while x - starts[first] > tol:
                first += 1
            align = max(align, j - first + 1)
        if align < max(4, .43 * len(right)) or starts[0] - g > w * .10:
            continue
        yl = sorted(center(l["bbox"]) for l in left)
        yr = sorted(center(l["bbox"]) for l in right)
        lo, hi = max(yl[0], yr[0]), min(yl[-1], yr[-1])
        if hi - lo < max(40, h * .09) or min(sum(lo <= y <= hi for y in ys) for ys in (yl, yr)) < 3:
            continue
        crossing = sum(lo <= center(l["bbox"]) <= hi for l in spans)
        if crossing > max(1, min(len(left), len(right)) * .27):
            continue
        gap_center = (max(l["bbox"][2] for l in left) + starts[0]) / 2
        score = 2 * min(len(left), len(right)) + align - 4 * crossing - abs(g - gap_center) / (w * .025)
        candidates.append((score, -abs(pct - 50), g, crossing, align))
    if not candidates:
        return [], None
    score, _, g, crossing, align = max(candidates)
    return [round(g, 2)], {"score": round(score, 2), "crossing_lines_in_overlap": crossing, "aligned_right_starts": align}



def narrow_gutter(bands, frame):
    """Recover short, repeated gaps hidden inside merged baseline bands."""
    x0, top, x1, bottom = frame
    w, h = x1 - x0, bottom - top
    eligible = []
    for row in bands:
        y = median(center(v['bbox']) for v in row)
        if len(row) < 6 or not top + .07*h <= y <= bottom - .07*h:
            continue
        if row[-1]['bbox'][2] - row[0]['bbox'][0] < .47*w:
            continue
        eligible.append((row, y))
    if len(eligible) < 7:
        return [], None
    options = []
    for pct in range(33, 68):
        x = x0 + w*pct/100
        hits, blocked = [], []
        for row, y in eligible:
            for i in range(2, len(row)-3):
                left, right = row[i]['bbox'], row[i+1]['bbox']
                size = min(left[3]-left[1], right[3]-right[1])
                if not left[2]+.6 < x < right[0]-.6 or not max(8, .85*size) <= right[0]-left[2] <= .16*w:
                    continue
                if left[2]-row[0]['bbox'][0] < .17*w or row[-1]['bbox'][2]-right[0] < .17*w:
                    continue
                hits.append((y, row[0]['bbox'][0], right[0], left[2]))
                break
            else:
                if row[0]['bbox'][0] < x < row[-1]['bbox'][2]:
                    blocked.append(y)
        if len(hits) < 7:
            continue
        left_start = median(v[1] for v in hits)
        right_start = median(v[2] for v in hits)
        aligned = [v for v in hits if abs(v[1]-left_start) <= 8 and abs(v[2]-right_start) <= 4]
        if len(aligned) < max(7, .75*len(hits)):
            continue
        lo, hi = aligned[0][0], aligned[-1][0]
        if hi-lo < max(60, .12*h) or sum(lo <= y <= hi for y in blocked) > max(2, .23*len(aligned)):
            continue
        middle = (median(a[3] for a in aligned) + median(a[2] for a in aligned))/2
        options.append((len(aligned), -abs(x-middle), x, round(hi-lo, 2)))
    if not options:
        return [], None
    count, _, x, extent = max(options)
    return [round(x, 2)], {'method': 'repeated_word_gap', 'aligned_bands': count, 'vertical_extent_pt': extent}


def row_parts(row):
    groups = []
    for w in row:
        if not groups or w['bbox'][0] - groups[-1][-1]['bbox'][2] >= max(10, .95*(w['bbox'][3]-w['bbox'][1])):
            groups.append([])
        groups[-1].append(w)
    return [make_line(g) for g in groups]


def box_overlaps(a, b):
    return min(a[2], b[2])-max(a[0], b[0]) > 1 and min(a[3], b[3])-max(a[1], b[1]) > 1


def aligned_tables(bands, core, ruled, gutters, frame):
    """Caption-led borderless grids. Keep body lines; the inferred table is a secondary view."""
    out = []
    width = frame[2]-frame[0]
    captions = [l for l in core if TABLE_CAPTION.match(l['text']) and len(l['text']) <= 210]
    for caption in captions:
        b = caption['bbox']
        # Try this column first, then the full width for genuinely spanning grids.
        left = max((g for g in gutters if g < b[0]), default=frame[0])
        right = min((g for g in gutters if g > b[2]), default=frame[2])
        for x0, x1 in dict.fromkeys(((left, right), (frame[0], frame[2]))):
            nearby = []
            for row in bands:
                y = median(center(w['bbox']) for w in row)
                if y <= b[3] + 1:
                    continue
                if y > b[3] + 195:
                    break
                words = [w for w in row if x0 <= (w['bbox'][0]+w['bbox'][2])/2 < x1]
                if not words:
                    continue
                # Later captions or hard vertical breaks terminate the candidate.
                row_text = ' '.join(w['text'] for w in words)
                if CAPTION.match(row_text) or MAJOR.match(row_text):
                    break
                if (not nearby and y-b[3] > 43) or (nearby and y-nearby[-1][0] > 25):
                    break
                nearby.append((y, row_parts(words)))
            candidates = []
            for i, (_, seed) in enumerate(nearby[:5]):
                if not 2 <= len(seed) <= 8 or abs(seed[0]['bbox'][0]-b[0]) > .13*width:
                    continue
                aligned = [seed]
                for _, trial in nearby[i+1:]:
                    put = [None]*len(seed)
                    for cell in trial:
                        cb = cell['bbox']
                        options = [(min(abs(cb[k]-anchor['bbox'][k]) for k in (0, 2)), c)
                                   for c, anchor in enumerate(seed) if put[c] is None]
                        if not options:
                            break
                        dist, j = min(options)
                        if dist > 7.5 or (j and put[j-1] and cb[0] < put[j-1]['bbox'][2]):
                            break
                        put[j] = cell
                    else:
                        if put[0] is not None and sum(v is not None for v in put) >= 2:
                            chosen = [v for v in put if v]
                            if all(v1['bbox'][2] <= v2['bbox'][0] for v1, v2 in zip(chosen, chosen[1:])):
                                aligned.append(put)
                                continue
                    break
                if len(aligned) < 3:
                    continue
                data_rows = sum(any(v and NUMBER_CELL.match(v['text']) for v in row[1:]) for row in aligned[1:])
                if data_rows < 2:
                    continue
                used = [v for row in aligned for v in row if v]
                tb = box(used)
                # Avoid duplicating a ruled grid, and don't blend columns with separate headings.
                if any(box_overlaps(tb, t['bbox']) for t in ruled + out):
                    continue
                if any(tb[0] < g < tb[2] and x1-x0 >= width*.97 and b[2] < g for g in gutters):
                    continue
                count = sum(bool(v) for row in aligned for v in row)
                if count / (len(seed)*len(aligned)) < .76 or any(sum(bool(row[j]) for row in aligned) < 2 for j in range(len(seed))):
                    continue
                candidates.append((len(aligned), count, -i, tb, aligned, used))
            if candidates:
                _, _, _, tb, aligned, used = max(candidates, key=lambda a: a[:3])
                out.append({'kind': 'table_candidate', 'method': 'caption_aligned_words', 'bbox': tb,
                            'caption_bbox': b, 'caption_text': caption['text'],
                            'rows': [[v['text'] if v else None for v in row] for row in aligned],
                            'cell_bboxes': [[v['bbox'] if v else None for v in row] for row in aligned],
                            'source_lines': used, 'flags': ['verify_table_cell_structure', 'body_text_preserved',
                                                           'null_means_no_word_assigned']})
                break
    return out


def margin_key(line, frame):
    x, y, xr, yb = frame
    b = line["bbox"]
    side = "top" if b[3] < y + (yb - y) * .08 else "bottom" if b[1] > yb - (yb - y) * .08 else None
    t = line["text"].strip()
    if not side or not t:
        return None
    zone = min(3, max(0, int(4 * ((b[0] + b[2]) / 2 - x) / (xr - x))))
    number = FOOTNUM.fullmatch(t)
    return side, zone, "page_number" if number else t.casefold(), int(number[1]) if number else None


def table_candidates(page, lines):
    out, claimed = [], set()
    for t in sorted(page.find_tables({"vertical_strategy": "lines", "horizontal_strategy": "lines"}), key=lambda a: (a.bbox[1], a.bbox[0])):
        rows = t.extract()
        if len(rows) < 2 or max(map(len, rows), default=0) < 2:
            continue
        if sum(bool(v and v.strip()) for row in rows for v in row) < 4:
            continue
        bbox = [round(v, 2) for v in t.bbox]
        # Split before claiming if a cell grid shares a line with a non-table region.
        indices = [i for i, l in enumerate(lines) if i not in claimed and all(within(w["bbox"], t.bbox) for w in l["words"])]
        boundary = [i for i, l in enumerate(lines) if i not in claimed and i not in indices and any(within(w["bbox"], t.bbox) for w in l["words"])]
        if not indices and not boundary:
            continue
        claimed.update(indices)
        out.append({"kind": "table_candidate", "method": "ruled_grid", "bbox": bbox, "rows": rows,
                    "cell_bboxes": [[list(map(lambda v: round(v, 2), cell)) if cell is not None else None for cell in r.cells] for r in t.rows],
                    "source_lines": [lines[i] for i in indices],
                    "flags": ["verify_table_cell_structure"] + (["boundary_words_retained_in_body"] if boundary else [])})
    return [l for i, l in enumerate(lines) if i not in claimed], out


def locate_order(lines, gutters):
    if not gutters:
        for l in lines:
            l["column"] = 1
        return sorted(lines, key=lambda l: (center(l["bbox"]), l["bbox"][0]))
    for l in lines:
        x0, _, x1, _ = l["bbox"]
        l["column"] = None if any(x0 + 1 < g < x1 - 1 for g in gutters) else 1 + sum(g <= (x0 + x1) / 2 for g in gutters)
    output, band = [], []
    for l in sorted(lines, key=lambda it: (center(it["bbox"]), it["bbox"][0])):
        if l["column"] is None:
            # Crossing objects use vertical center; overlap with other columns is review-worthy.
            if any(other["column"] is not None and min(l["bbox"][3], other["bbox"][3]) - max(l["bbox"][1], other["bbox"][1]) > 2 for other in lines):
                l["flags"].append("spanning_overlap_check")
            output.extend(sorted(band, key=lambda t: (t["column"], center(t["bbox"]), t["bbox"][0])))
            output.append(l)
            band = []
        else:
            band.append(l)
    output.extend(sorted(band, key=lambda t: (t["column"], center(t["bbox"]), t["bbox"][0])))
    return output


def classify(lines, body, frame, page_number):
    for l in lines:
        if l["kind"] != "line":
            continue
        s = l["text"].strip()
        if CAPTION.match(s):
            l["kind"] = "caption_candidate"
        elif MAJOR.match(s) or SECTION.match(s) and (l["bold"] or l["font_size"] > body * 1.06):
            l["kind"] = "heading_candidate"
        elif page_number == 1 and l["bbox"][1] < frame[1] + .25 * (frame[3] - frame[1]) and l["font_size"] > body * 1.37:
            l["kind"] = "title_candidate"
        elif l["bbox"][1] > frame[1] + .80 * (frame[3] - frame[1]) and l["font_size"] < body * .85:
            l["kind"] = "footnote_candidate"
        elif MATH.search(s) and re.search(r"\(\s*\d+(?:[.a-zA-Z]\d*)?\s*\)\s*$", s):
            l["kind"] = "equation_candidate"


def pages_arg(s, total):
    if s == "all":
        return list(range(1, total + 1))
    selected = set()
    for token in s.split(","):
        m = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", token.strip())
        if not m:
            raise ValueError(f"invalid page selector: {token!r}")
        a, b = int(m[1]), int(m[2] or m[1])
        if not 1 <= a <= b <= total:
            raise ValueError(f"page selector outside 1-{total}: {token}")
        selected.update(range(a, b + 1))
    return sorted(selected)


def dump(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8")
    tmp.replace(path)


def extract_page(page, margin_peers, cfg):
    frame = [round(v, 2) for v in page.bbox]
    n = page.page_number
    clean = page.dedupe_chars(tolerance=.65)
    raw = clean.extract_words(return_chars=True, expand_ligatures=False, y_tolerance=2, x_tolerance_ratio=.22)
    normal = [word_record(w) for w in raw if w["upright"]]
    rotated = [make_line([word_record(w)]) for w in raw if not w["upright"]]
    manual_gutters = [round(frame[0] + x * page.width, 2) for x in cfg.gutters or []]
    bands = word_bands(normal)
    lines = make_lines(normal, manual_gutters, bands=bands)
    recovered, recovery_support = ([], None)
    if cfg.gutters is None and not cfg.no_gutter_recovery:
        recovered, recovery_support = narrow_gutter(bands, frame)
        if recovered:
            lines = make_lines(normal, recovered, bands=bands)
    body_size = median(l["font_size"] for l in lines) if lines else 10
    core, marginal, notices = [], [], []
    for line in lines:
        key = margin_key(line, frame)
        if key:
            side, zone, text, num = key
            if any((side, zone, text, num + peer - n if num is not None else None) in keys
                   for peer, keys in margin_peers.items()):
                line["kind"] = "page_number" if num is not None else "running_" + side
                marginal.append(line)
                continue
        core.append(line)
    for l in rotated:
        l["kind"] = "rotated_text_candidate"
        marginal.append(l)
    if rotated or page.rotation:
        notices.append("rotation_or_non_upright_text_review")
    image_boxes = [coords(im) for im in page.images]
    if len(normal) < 8:
        notices.append("low_text_coverage_check_render_and_ocr_if_needed")
    elif any((r[2]-r[0]) * (r[3]-r[1]) > page.width * page.height * .50 for r in image_boxes):
        notices.append("large_image_with_text_layer_verify_ocr_or_mixed_region")
    if any("unmapped_glyph" in l["flags"] for l in lines + rotated):
        notices.append("unmapped_glyph_detected")
    core_backup = core
    tables = []
    if not cfg.no_tables and len(normal) >= 4:
        try:
            core, tables = table_candidates(clean, core)
        except Exception as exc:
            core = core_backup
            notices.append(f"table_detection_error:{type(exc).__name__}")
    classify(core, body_size, frame, n)
    if cfg.gutters is not None:
        gutters, support = manual_gutters, {"manual_override": True}
    elif recovered:
        gutters, support = recovered, recovery_support
    else:
        gutters, support = auto_gutter(core, frame)
    annotations = []
    if not cfg.no_tables and not cfg.no_aligned_tables and len(normal) >= 4:
        try:
            annotations = aligned_tables(bands, core, tables, gutters, frame)
        except Exception as exc:
            notices.append(f"table_detection_error:{type(exc).__name__}")
    mode = "bands_then_columns" if gutters else "geometric_top_to_bottom"
    if not gutters and len(core) >= 8:
        notices.append("no_supported_gutter_check_render_if_layout_is_complex")
    ordered = locate_order(core + tables, gutters)
    # Secondary views never drive primary reading order or consume native words.
    keyed = {tuple(a['caption_bbox']): a for a in annotations}
    ordered = [v for l in ordered for v in ((l, keyed[tuple(l['bbox'])]) if tuple(l['bbox']) in keyed else (l,))]
    def word_key(word):
        return word['text'], tuple(word['bbox'])
    primary = Counter(word_key(w) for l in core + marginal for w in l['words'])
    primary.update(word_key(w) for t in tables for l in t['source_lines'] for w in l['words'])
    expected = Counter(word_key(w) for w in normal)
    expected.update(word_key(w) for l in rotated for w in l['words'])
    missing = sum((expected-primary).values())
    unexpected = sum((primary-expected).values())
    if missing or unexpected:
        notices.append('word_coverage_mismatch')
    for i, block in enumerate(ordered + marginal, 1):
        block["id"] = f"p{n:04d}.b{i:04d}"
        for j, line in enumerate(block.get("source_lines", []), 1):
            line["id"] = f"{block['id']}.l{j:03d}"
    return {"pdf_page": n, "bbox": frame, "width_pt": page.width, "height_pt": page.height,
            "layout": {"mode": mode, "gutters_x_pt": gutters, "support": support},
            "content": ordered, "marginal": marginal, "image_bboxes_candidates": image_boxes,
            "notices": notices, "text_word_count": len(normal) + len(rotated),
            "word_audit": {"missing_primary": missing, "unexpected_primary": unexpected,
                           "secondary_table_views_excluded": len(annotations)}}


def margin_peers(pdf, n, cache):
    def keys(i):
        if i not in cache:
            try:
                p = pdf.pages[i - 1]
                # Crop neither case content nor the available review frame. Limit the word scan to narrow bands.
                x, y, xr, yb = p.bbox
                gap = (yb - y) * .08
                words = []
                for region in ((x, y, xr, y + gap), (x, yb - gap, xr, yb)):
                    part = p.within_bbox(region).dedupe_chars(tolerance=.65)
                    words.extend(word_record(w) for w in part.extract_words(return_chars=True, expand_ligatures=False,
                                 y_tolerance=2, x_tolerance_ratio=.22) if w["upright"])
                cache[i] = {k for l in make_lines(words) if (k := margin_key(l, p.bbox)) is not None}
            except Exception:
                cache[i] = set()
            finally:
                pdf.pages[i - 1].close()
        return cache[i]
    return {i: keys(i) for i in (n - 1, n + 1) if 1 <= i <= len(pdf.pages)}


def render(page, rec, out, stem):
    from PIL import ImageDraw
    scale = min(1.65, 2100 / max(page.width, page.height))
    frame = rec["bbox"]
    im = page.to_image(resolution=72 * scale, antialias=True, force_mediabox=True)
    original = im.original.convert("RGB")
    original.save(out / f"{stem}.png")
    overlay = original.copy()
    draw = ImageDraw.Draw(overlay)
    sx, sy = overlay.width / page.width, overlay.height / page.height
    for g in rec["layout"]["gutters_x_pt"]:
        px = (g - frame[0]) * sx
        draw.line((px, 0, px, overlay.height), fill="#bb5420", width=2)
    for l, is_margin in [(x, False) for x in rec["content"]] + [(x, True) for x in rec["marginal"]]:
        x, y, xr, yb = l["bbox"]
        x, y, xr, yb = ((x-frame[0])*sx, (y-frame[1])*sy, (xr-frame[0])*sx, (yb-frame[1])*sy)
        color = "#946001" if is_margin else "#145f47" if l.get("column") == 1 else "#155a9f"
        draw.rectangle((x, y, xr, yb), outline=color, width=1)
        s = l["id"].split(".")[-1][1:].lstrip("0")
        xx = max(0, int(x) - 6 * len(s) - 4)
        draw.rectangle((xx, y, max(xx, x - 1), y + 10), fill="white")
        draw.text((xx, y - 2), s, fill=color)
    overlay.save(out / f"{stem}-overlay.png")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--pages", default="all")
    ap.add_argument("--gutters", type=lambda s: [float(x) for x in s.split(",")])
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--no-tables", action="store_true")
    ap.add_argument("--no-aligned-tables", action="store_true", help="keep ruled tables but disable caption-aligned candidates")
    ap.add_argument("--no-gutter-recovery", action="store_true", help="disable narrow word-gap recovery")
    cfg = ap.parse_args(argv)
    if cfg.gutters is not None and (any(not math.isfinite(x) or not .10 <= x <= .90 for x in cfg.gutters)
                                   or any(b-a < .08 for a,b in zip(cfg.gutters,cfg.gutters[1:]))):
        ap.error("--gutters needs ascending fractions of page width from .10 to .90, at least .08 apart")
    cfg.out.mkdir(parents=True, exist_ok=True)
    idx = {"source_file": cfg.pdf.name, "status": "running", "pages": [],
           "options": {"pages": cfg.pages, "gutters": cfg.gutters, "render": cfg.render, "tables": not cfg.no_tables, "aligned_tables": not (cfg.no_tables or cfg.no_aligned_tables),
                       "gutter_recovery": not cfg.no_gutter_recovery}}
    try:
        import pdfplumber
        with cfg.pdf.open("rb") as source:
            digest = hashlib.sha256()
            for chunk in iter(lambda: source.read(1 << 20), b""):
                digest.update(chunk)
        idx["source_sha256"] = digest.hexdigest()
        idx["backend"] = "pdfplumber " + pdfplumber.__version__
        with pdfplumber.open(cfg.pdf) as pdf:
            total = len(pdf.pages)
            if not total:
                raise ValueError("PDF has no accessible pages")
            selection = pages_arg(cfg.pages, total)
            idx.update(page_count=total, selected_pages=selection)
            dump(cfg.out / "index.json", idx)
            cache = {}
            for n in selection:
                page = pdf.pages[n - 1]
                stem = f"p{n:04d}"
                try:
                    rec = extract_page(page, margin_peers(pdf, n, cache), cfg)
                    if cfg.render:
                        try:
                            render(page, rec, cfg.out, stem)
                        except Exception as exc:
                            rec["notices"].append(f"render_failed:{type(exc).__name__}")
                    dump(cfg.out / f"{stem}.json", rec)
                    text = []
                    for block in rec["content"] + rec["marginal"]:
                        value = block.get("text", "")
                        if block["kind"] == "table_candidate":
                            value = json.dumps(block["rows"], ensure_ascii=False)
                        text.append(f"[{block['id']} {block['kind']}] {value}")
                    (cfg.out / f"{stem}.txt").write_text("\n".join(text) + "\n", encoding="utf-8")
                    hard_review = ("low_text_coverage", "unmapped_glyph", "render_failed", "table_detection_error", "word_coverage_mismatch")
                    status = "needs_review" if not rec["content"] or any(x.startswith(hard_review) for x in rec["notices"]) else "extracted"
                    idx["pages"].append({"pdf_page": n, "status": status, "json": stem + ".json", "text": stem + ".txt",
                                         "block_count": len(rec["content"]), "layout": rec["layout"], "notices": rec["notices"],
                                         "word_audit": rec["word_audit"]})
                except Exception as exc:
                    idx["pages"].append({"pdf_page": n, "status": "error", "error": f"{type(exc).__name__}: {exc}"})
                finally:
                    page.close()
                dump(cfg.out / "index.json", idx)
        idx["status"] = "parsed" if all(p["status"] == "extracted" for p in idx["pages"]) else "partial"
    except Exception as exc:
        idx["status"] = "error"
        idx["error"] = f"{type(exc).__name__}: {exc}"
    dump(cfg.out / "index.json", idx)
    print(f"{idx['status']}: {len(idx['pages'])} page record(s); {cfg.out / 'index.json'}")
    return 2 if idx["status"] == "error" or all(p["status"] == "error" for p in idx["pages"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())

