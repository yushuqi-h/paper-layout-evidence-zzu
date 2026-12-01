#!/usr/bin/env python3
"""Build editable, evidence-linked research slides and render the actual PPTX."""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write(path, obj):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def field(value, limit, name):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f'{name}: expected nonempty text up to {limit} characters')
    if any(ord(c) < 32 and c not in '\t\n\r' for c in value):
        raise ValueError(f'{name}: contains unsupported control characters')
    return value.strip()


def check_list(value, low, high, name):
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ValueError(f'{name}: expected {low}–{high} items')
    return value


def normals(s):
    return re.sub(r'\s+', ' ', s).strip()


def validate(plan_path):
    plan = read(plan_path)
    title = field(plan['title'], 104, 'title')
    font = field(plan.get('font', 'DejaVu Sans'), 80, 'font')
    sources = {}
    for i, item in enumerate(check_list(plan['sources'], 1, 20, 'sources'), 1):
        key = field(item['id'], 50, 'source id')
        if key in sources:
            raise ValueError(f'duplicate source {key}')
        location = plan_path.parent / item['layout_dir']
        idx = read(location / 'index.json')
        if idx.get('status') not in ('parsed', 'partial'):
            raise ValueError(f'source {key}: layout index is not complete')
        sources[key] = {'id': key, 'number': i, 'label': field(item['label'], 140, 'source label'),
                        'layout_source_file': idx['source_file'], 'source_sha256': idx.get('source_sha256'),
                        'pages': {p['pdf_page'] for p in idx['pages'] if p['status'] != 'error'}, 'dir': location}
    page_cache = {}

    def refs(values):
        resolved = []
        seen = set()
        for r in check_list(values, 1, 16, 'refs'):
            source = sources.get(r['source'])
            p = r['page']
            if source is None or type(p) is not int or p not in source['pages']:
                raise ValueError(f'unknown source/page: {r["source"]} p. {p}')
            b = r['block']
            q = normals(field(r['quote'], 250, 'quote'))
            k = (r['source'], p)
            if k not in page_cache:
                d = read(source['dir'] / f'p{p:04d}.json')
                if d['pdf_page'] != p:
                    raise ValueError(f'page record mismatch: {k}')
                children = (child for item in d['content'] for child in item.get('source_lines', []))
                page_cache[k] = {item['id']: item for item in [*d['content'], *d['marginal'], *children]}
            block = page_cache[k].get(b)
            if block is None or q not in normals(block.get('text', '')):
                raise ValueError(f'quote not found in {r["source"]} page {p} block {b}')
            if 'unmapped_glyph' in block.get('flags', []) and re.search(r'\(cid:\d+\)|\ufffd|[\ue000-\uf8ff]', q):
                raise ValueError(f'undecoded glyph in evidence for page {p} block {b}')
            tag = (*k, b, q)
            if tag not in seen:
                seen.add(tag)
                resolved.append({'source': r['source'], 'source_number': source['number'], 'pdf_page': p,
                                 'block_id': b, 'bbox_pt': block['bbox'], 'quote': q})
        return resolved

    slides = []
    for i, spec in enumerate(check_list(plan['slides'], 1, 30, 'slides'), 1):
        slide = {'slide': i, 'title': field(spec['title'], 105, 'slide title'),
                 'section': field(spec.get('section', 'Research briefing'), 56, 'section'),
                 'notes': field(spec['notes'], 4500, 'speaker notes'), 'claims': []}
        has_table = 'table' in spec
        for j, item in enumerate(check_list(spec['claims'], 1, 2 if has_table else 3, 'slide claims'), 1):
            kind = item.get('kind', 'reported')
            if kind not in ('reported', 'interpretation'):
                raise ValueError(f'slide {i}, claim {j}: unknown claim kind {kind}')
            slide['claims'].append({'id': f's{i}.c{j}', 'text': field(item['text'], 115 if has_table else 175, 'claim'),
                                    'kind': kind, 'refs': refs(item['refs'])})
        if has_table:
            t = spec['table']
            headers = [field(v, 30, 'column label') for v in check_list(t['headers'], 2, 4, 'table headers')]
            rows = []
            for row in check_list(t['rows'], 1, 3, 'table rows'):
                rows.append([v if v == '' else field(v, 34, 'cell')
                             for v in check_list(row, len(headers), len(headers), 'table columns')])
            slide['table'] = {'headers': headers, 'rows': rows, 'refs': refs(t['refs'])}
        slides.append(slide)
    clean_sources = [{k: v for k, v in s.items() if k not in ('dir', 'pages')} for s in sources.values()]
    return title, font, clean_sources, slides


def evidence_footer(s):
    all_refs = [r for c in s['claims'] for r in c['refs']] + s.get('table', {}).get('refs', [])
    groups = {}
    for ref in all_refs:
        groups.setdefault(ref['source_number'], set()).add(ref['pdf_page'])
    return 'Evidence  ' + '  |  '.join(f'[{n}] p. ' + ', '.join(map(str, sorted(ps))) for n, ps in sorted(groups.items()))


def notes_text(slide, sources):
    result = [slide['notes'], '', 'Evidence anchors (physical PDF pages):']
    for claim in slide['claims'] + ([dict(slide['table'], id='table')] if 'table' in slide else []):
        result.append(claim['id'])
        for r in claim['refs']:
            label = sources[r['source_number'] - 1]['label']
            result.append(f'  {label}, p. {r["pdf_page"]}, {r["block_id"]}: “{r["quote"]}”')
    return '\n'.join(result)


def build(path, title, font, sources, slides):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches, Pt

    rs = Presentation()
    rs.slide_width, rs.slide_height = Inches(13.3333), Inches(7.5)
    rs.core_properties.title = title

    def color(hex_value):
        return RGBColor.from_string(hex_value)

    def style(run, size, fg, bold=False):
        run.font.name = font
        run.font.size, run.font.bold, run.font.color.rgb = Pt(size), bold, color(fg)
        props = run._r.get_or_add_rPr()
        for tag in ('a:ea', 'a:cs'):
            entry = OxmlElement(tag)
            entry.set('typeface', font)
            props.append(entry)

    def text_box(slide, x, y, w, h, s, size, fg, *, bold=False, align=PP_ALIGN.LEFT):
        sh = slide.shapes.add_textbox(*(Inches(v) for v in (x, y, w, h)))
        tf = sh.text_frame
        tf.clear()
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        tf.vertical_anchor = MSO_ANCHOR.TOP
        p = tf.paragraphs[0]
        p.alignment, p.line_spacing = align, 1.09
        run = p.add_run()
        run.text = s
        style(run, size, fg, bold)
        return sh

    for spec in slides:
        slide = rs.slides.add_slide(rs.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = color('FFFFFF')
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(.65), Inches(.97), Inches(.46), Inches(.042))
        bar.fill.solid()
        bar.fill.fore_color.rgb = color('16736C')
        bar.line.fill.background()
        text_box(slide, .65, .41, 11.9, .32, spec['section'], 14, '16736C', bold=True)
        text_box(slide, .65, 1.16, 12.0, 1.38, spec['title'], 30, '142C43', bold=True)
        table = spec.get('table')
        for i, c in enumerate(spec['claims']):
            y = (2.70 + i * .73) if table else (2.76 + i * 1.20)
            claim = ('Interpretation: ' if c['kind'] == 'interpretation' else '') + c['text']
            num = str(i + 1).zfill(2)
            text_box(slide, .68, y + .04, .46, .37, num, 15, '16736C', bold=True)
            text_box(slide, 1.30, y, 11.3, .72 if table else 1.04, claim, 17 if table else 20, '18374C')
        if table:
            matrix = [table['headers'], *table['rows']]
            tbl = slide.shapes.add_table(len(matrix), len(matrix[0]), Inches(1.30), Inches(4.20),
                                         Inches(10.95), Inches(.51 * len(matrix))).table
            for y, row in enumerate(matrix):
                for x, val in enumerate(row):
                    cell = tbl.cell(y, x)
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = color('195E62' if y == 0 else 'EAF3F5' if y % 2 else 'F4F8FA')
                    cell.margin_top, cell.margin_bottom = Inches(.04), Inches(.04)
                    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                    p = cell.text_frame.paragraphs[0]
                    run = p.add_run()
                    run.text = val
                    style(run, 14, 'FFFFFF' if y == 0 else '18374C', y == 0)
        text_box(slide, .66, 6.92, 11.28, .46, evidence_footer(spec), 10, '435D6B')
        text_box(slide, 12.19, 6.92, .49, .28, str(spec['slide']).zfill(2), 11, '16736C', align=PP_ALIGN.RIGHT)
        slide.notes_slide.notes_text_frame.text = notes_text(spec, sources)
    rs.save(path)


# Keep the Windows-only adapter in the allowed Python resource.
POWERPOINT_ADAPTER = r'''
$ErrorActionPreference = 'Stop'
$app = $null
$pres = $null
try {
    $app = New-Object -ComObject PowerPoint.Application
    # Open read-only without a visible deck window. Do not quit the app: COM can share the user's existing instance.
    $pres = $app.Presentations.Open([IO.Path]::GetFullPath($env:BOHR_LOCAL_RENDER_DECK), -1, 0, 0)
    $pres.SaveAs([IO.Path]::GetFullPath($env:BOHR_LOCAL_RENDER_PDF), 32)
} finally {
    if ($null -ne $pres) { $pres.Close(); [void][Runtime.InteropServices.Marshal]::ReleaseComObject($pres) }
    if ($null -ne $app) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($app) }
}
'''

def render(deck, n, requested, png):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    options = []
    lo = shutil.which('soffice') or shutil.which('libreoffice')
    ps = (shutil.which('powershell') or shutil.which('pwsh')) if os.name == 'nt' else None
    if requested in ('auto', 'libreoffice') and lo:
        options.append(('libreoffice', lo))
    if requested in ('auto', 'powerpoint') and ps:
        options.append(('powerpoint', ps))
    output = deck.parent
    result = {'status': 'missing', 'attempts': []}
    with tempfile.TemporaryDirectory(prefix='paper-deck-') as t:
        work = Path(t)
        for engine, exe in options:
            pdf = work / (deck.stem + '.pdf')
            if pdf.exists():
                pdf.unlink()
            env = None
            if engine == 'libreoffice':
                cmd = [exe, '-env:UserInstallation=' + (work/'profile').as_uri(), '--headless', '--convert-to', 'pdf',
                       '--outdir', str(work), str(deck)]
            else:
                encoded = base64.b64encode(POWERPOINT_ADAPTER.encode('utf-16le')).decode('ascii')
                cmd = [exe, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded]
                env = dict(os.environ, BOHR_LOCAL_RENDER_DECK=str(deck), BOHR_LOCAL_RENDER_PDF=str(pdf))
            try:
                process = subprocess.run(cmd, env=env, capture_output=True, text=True, errors='replace', timeout=85)
                if process.returncode:
                    raise RuntimeError(f'exit {process.returncode}: {(process.stderr or process.stdout).strip()[-900:]}')
                if not pdf.is_file():
                    raise RuntimeError('render command did not produce a PDF')
                count = len(PdfReader(pdf).pages)
                if count != n:
                    raise RuntimeError(f'preview has {count} PDF pages for {n} slides')
                shutil.copyfile(pdf, output / 'preview.pdf')
            except (OSError, ValueError, RuntimeError, PdfReadError, subprocess.SubprocessError) as exc:
                result['attempts'].append({'engine': engine, 'error': str(exc)})
            else:
                result.update(status='rendered', engine=engine, pdf='preview.pdf', pages=count)
                break
        if png and result['status'] == 'rendered':
            ppm = shutil.which('pdftoppm')
            if not ppm:
                result['png_status'] = 'pdftoppm not available; PDF preview kept'
            else:
                try:
                    cmd = [ppm, '-r', '120', '-png', str(output / 'preview.pdf'), str(work / 'preview')]
                    subprocess.run(cmd, check=True, capture_output=True, timeout=50)
                    imgs = sorted(work.glob('preview-*.png'))
                    if len(imgs) != n:
                        raise ValueError(f'expected {n} PNG pages, got {len(imgs)}')
                    for im in imgs:
                        shutil.copyfile(im, output / im.name)
                    result['pngs'] = [i.name for i in imgs]
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    result['png_status'] = f'{type(exc).__name__}: {exc}'
    if not options:
        result['reason'] = 'render disabled' if requested == 'none' else 'requested Office renderer not found'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--renderer', choices=['auto', 'libreoffice', 'powerpoint', 'none'], default='auto')
    parser.add_argument('--png', action='store_true')
    ns = parser.parse_args()
    out = ns.out.resolve()
    out.mkdir(exist_ok=True, parents=True)
    if any(out.iterdir()):
        parser.error('--out must be an empty directory to prevent stale decks or previews')
    status = {'status': 'error'}
    code = 1
    try:
        title, font, sources, slides = validate(ns.plan.resolve())
        deck = out / 'presentation.pptx'
        build(deck, title, font, sources, slides)
        write(out / 'evidence-map.json', {'title': title, 'sources': sources, 'slides': slides,
                                          'coordinate_system': 'PDF points: x0, top, x1, bottom; physical pages are 1-based'})
        body = [f'# {title}\n']
        for s in slides:
            body.append(f'## {s["slide"]}. {s["title"]}\n\n{notes_text(s, sources)}\n')
        (out / 'speaker-notes.md').write_text('\n'.join(body), encoding='utf-8')
        status.update(status='partial', pptx=deck.name, slides=len(slides), evidence_map='evidence-map.json',
                      notes='speaker-notes.md', deck_sha256=hashlib.sha256(deck.read_bytes()).hexdigest(),
                      review_required='open rendered pages and check text, fonts, evidence and layout')
        code = 2
        status['preview'] = render(deck, len(slides), ns.renderer, ns.png)
        if status['preview']['status'] == 'rendered':
            status['status'] = 'rendered_pending_visual_review'
            code = 0
    except Exception as exc:
        status['error'] = f'{type(exc).__name__}: {exc}'
    write(out / 'deck-status.json', status)
    print(status['status'])
    return code


if __name__ == '__main__':
    raise SystemExit(main())
