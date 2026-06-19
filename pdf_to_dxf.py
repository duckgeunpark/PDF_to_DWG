"""
PDF (vector) -> DXF converter (quality-first).

Extracts vector paths and text from a vector PDF page and writes them into a
DXF file (R2018). Raster images in the PDF are ignored.

Quality features:
  * connected line segments are merged into single LWPOLYLINE entities
    (instead of thousands of disconnected LINEs) -> editable, snappable, light
  * Bezier curves are kept as true SPLINE entities (no segment approximation)
  * PDF stroke width is mapped to DXF lineweight
  * PDF dash patterns are reproduced as custom LINETYPEs
  * filled paths ('f'/'fs') are rendered as HATCH entities

Some PDFs draw their text as vector outlines *and* keep an invisible searchable
text layer. Emitting both makes every label appear doubled, so text emission is
controlled by --text:
  * auto (default): if the page draws its glyphs as vector outlines, keep those
    (correct) outlines and do NOT emit text -- many CAD PDFs have a broken
    character map, so extracted text is the wrong characters/size/position.
    Otherwise emit a TEXT entity per span.
  * always: always emit a TEXT entity per text span
  * never:  never emit text (rely on the vector outlines)

Usage:
    python pdf_to_dxf.py "Lay out.pdf" --page 1 --out "page1.dxf"
    python pdf_to_dxf.py "Lay out.pdf" --page 1 --text always
"""
import argparse
import math
import os
import re
import fitz  # PyMuPDF
import ezdxf
from ezdxf import path as epath


# Valid DXF lineweights in 1/100 mm.
LINEWEIGHTS = [0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80,
               90, 100, 106, 120, 140, 158, 200, 211]
PT_TO_MM = 25.4 / 72.0
# A DXF TEXT "height" is the capital-letter height, while a PDF font size is the
# em size. For typical fonts the cap height is ~0.66 of the em, so emitting text
# at the raw PDF size makes it ~1.5x too tall (overlapping / shifted). Scale it.
CAP_HEIGHT_RATIO = 0.66
# Cap height as a fraction of a glyph's rawdict bbox height (the font cell). The
# bbox spans ascender..descender; the inked capital height is ~0.75 of it
# (measured on these drawings), so scale the measured glyph height by this.
GLYPH_CAP_RATIO = 0.75
# A single, uniform horizontal squeeze applied to every TEXT. The original font
# is monospace, so a constant factor keeps columns aligned; AutoCAD/DWG TrueView
# render the substituted TrueType a little wider than the original, so trimming
# the width keeps text inside its boxes. Tune here if text is too wide/narrow.
TEXT_WIDTH_FACTOR = 0.92


def rgb_to_int(c):
    """PyMuPDF color is a float tuple (r,g,b) in 0..1 -> 0xRRGGBB int."""
    if c is None:
        return None
    r, g, b = [max(0, min(255, int(round(v * 255)))) for v in c]
    return (r << 16) + (g << 8) + b


def color_attribs(rgb_int, white_black_lines):
    """Color DXF attribs shared by strokes and text so text matches the lines.

    Pure black is mapped to ACI 7 (white on a dark model background, black on
    white paper) when white_black_lines is on; every other color is kept as a
    true-color value.
    """
    attribs = {}
    if rgb_int is not None:
        if white_black_lines and rgb_int == 0x000000:
            attribs["color"] = 7
        else:
            attribs["true_color"] = rgb_int
    return attribs


def layer_for_color(doc, rgb_int):
    """Create (once) and return a layer name grouped by color."""
    if rgb_int is None:
        return "0"
    name = f"C_{rgb_int:06X}"
    if name not in doc.layers:
        lay = doc.layers.add(name)
        lay.rgb = (rgb_int >> 16 & 255, rgb_int >> 8 & 255, rgb_int & 255)
    return name


def snap_lineweight(width_pt):
    """Map a PDF stroke width (points) to the nearest DXF lineweight."""
    if not width_pt or width_pt <= 0:
        return None
    mm100 = width_pt * PT_TO_MM * 100.0
    return min(LINEWEIGHTS, key=lambda lw: abs(lw - mm100))


def linetype_for_dashes(doc, dashes, cache):
    """Create (once) a LINETYPE from a PDF dash string like '[ 4.92 3 ] 0'.

    Returns the linetype name, or None for a solid line.
    """
    if not dashes or "[" not in dashes:
        return None
    inside = dashes[dashes.find("[") + 1:dashes.find("]")].strip()
    if not inside:
        return None  # solid -> CONTINUOUS
    try:
        nums = [float(x) for x in inside.split()]
    except ValueError:
        return None
    if not nums or all(n == 0 for n in nums):
        return None
    key = tuple(nums)
    if key in cache:
        return cache[key]
    # DXF pattern: [total_len, dash(+)/gap(-)/dot(0), ...]
    elems, total = [], 0.0
    for i, n in enumerate(nums):
        total += abs(n)
        elems.append(n if i % 2 == 0 else -n)  # even=dash, odd=gap
    name = f"DASH_{len(cache)}"
    try:
        doc.linetypes.add(name, pattern=[total] + elems, description=dashes)
    except Exception:
        return None
    cache[key] = name
    return name


def build_subpaths(items, P, close_all):
    """Turn PyMuPDF path items into a list of contiguous ezdxf Path objects."""
    TOL = 1e-6

    def same(a, b):
        return (a is not None and b is not None
                and abs(a.x - b.x) <= TOL and abs(a.y - b.y) <= TOL)

    subs, cur, last = [], None, None
    for it in items:
        op = it[0]
        if op == "l":  # line
            p1, p2 = it[1], it[2]
            if cur is None or not same(last, p1):
                cur = epath.Path(P(p1))
                subs.append(cur)
            cur.line_to(P(p2))
            last = p2
        elif op == "c":  # cubic bezier
            p1, p2, p3, p4 = it[1], it[2], it[3], it[4]
            if cur is None or not same(last, p1):
                cur = epath.Path(P(p1))
                subs.append(cur)
            cur.curve4_to(P(p4), P(p2), P(p3))
            last = p4
        elif op == "re":  # rectangle
            r = it[1]
            sp = epath.Path(P((r.x0, r.y0)))
            sp.line_to(P((r.x1, r.y0)))
            sp.line_to(P((r.x1, r.y1)))
            sp.line_to(P((r.x0, r.y1)))
            sp.close()
            subs.append(sp)
            cur = last = None
        elif op == "qu":  # quad
            q = it[1]
            sp = epath.Path(P(q.ul))
            sp.line_to(P(q.ur))
            sp.line_to(P(q.lr))
            sp.line_to(P(q.ll))
            sp.close()
            subs.append(sp)
            cur = last = None

    subs = [sp for sp in subs if len(sp.commands()) > 0]
    if close_all:
        for sp in subs:
            if not sp.is_closed:
                sp.close()
    return subs


def text_is_outlined(page, spans, frac=0.5):
    """True if the page draws its glyphs as vector geometry.

    Counts, for each text span, how many stroke-sized drawings fall inside the
    span bbox. If most spans are backed by such geometry the page renders text
    as outlines, so the (invisible) text layer would only duplicate it.
    """
    G = 20.0
    grid = {}
    for d in page.get_drawings():
        r = d["rect"]
        if r.width < 40 and r.height < 40:  # glyph-stroke sized
            cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
            grid.setdefault((int(cx // G), int(cy // G)), []).append((cx, cy))

    def backed(bb):
        x0, y0, x1, y1 = bb
        for gx in range(int(x0 // G), int(x1 // G) + 1):
            for gy in range(int(y0 // G), int(y1 // G) + 1):
                for cx, cy in grid.get((gx, gy), ()):  # noqa
                    if x0 <= cx <= x1 and y0 <= cy <= y1:
                        return True
        return False

    if not spans:
        return False
    hit = sum(1 for s in spans if backed(s["bbox"]))
    return hit >= frac * len(spans)


# Special characters used on drawings that a CAD .shx font can't render as a
# Unicode glyph -> map to AutoCAD %%-codes (%%d degree, %%c diameter, %%p +/-)
# or to an ASCII equivalent. AutoCAD draws the %%-codes correctly in any font;
# without this the chars show up as "?" (or a caret) or vanish.
_TEXT_FIXUPS = {
    # degree / temperature / angles. This drawing family encodes the degree
    # mark as a caret (e.g. "150^F", "90^ ELBOW", "0^"), so map "^" too.
    "^": "%%d", "°": "%%d", "℃": "%%dC", "℉": "%%dF",
    # plus/minus and diameter
    "±": "%%p",
    "⌀": "%%c", "∅": "%%c", "Ø": "%%c", "ø": "%%c",
    # single quotes / feet / prime
    "‘": "'", "’": "'", "‚": "'", "′": "'",
    # double quotes / inch / double prime
    "“": '"', "”": '"', "„": '"', "″": '"',
    # dashes / minus / bullet / middot / non-breaking space
    "–": "-", "—": "-", "―": "-", "−": "-",
    "•": "*", "·": ".", " ": " ",
    # multiplication / division
    "×": "x", "÷": "/",
    # superscripts (areas / volumes, e.g. mm^2)
    "¹": "1", "²": "2", "³": "3",
    # common vulgar fractions
    "½": "1/2", "¼": "1/4", "¾": "3/4",
    "⅓": "1/3", "⅔": "2/3",
    "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
}
_TEXT_TRANS = str.maketrans(_TEXT_FIXUPS)


def sanitize_text(s):
    """Map drawing special chars to AutoCAD %%-codes / ASCII so they render."""
    return s.translate(_TEXT_TRANS)


def _has_unrecoverable(s):
    """True if the text has a glyph the PDF font couldn't map to Unicode.

    PyMuPDF returns "?" (or U+FFFD) for glyphs without a ToUnicode entry --
    commonly fractions or the diameter mark on CAD drawings. We can't know which
    character it is, so such spans are kept as their real vector outline rather
    than emitted as a wrong "?".
    """
    return "?" in s or "�" in s


def font_file_for(font_name):
    """Pick a DXF text-style font file for a PDF font name.

    CAD-exported PDFs routinely mislabel their stroke text as "Times-Roman"
    (the embedded outlines are really a fixed-pitch monoline font), and the
    drawings align borderless tables by padding rows with spaces -- which only
    lines up with a *monospace* font. Default to Consolas: it is monospace (so
    tables stay aligned), it is a TrueType font so it renders with identical
    metrics in every viewer (unlike an .shx, whose width AutoCAD/TrueView and
    ezdxf each guess differently), and its character pitch (~0.86 of cap height)
    closely matches these drawings' original font, so text doesn't overflow.
    """
    n = (font_name or "").lower()
    if "arial" in n or "helvetica" in n or "sans" in n:
        return "arial.ttf"
    if "courier" in n:
        return "cour.ttf"
    # serif/Times/Roman/unknown -> a metric-stable monospace TrueType
    return "consola.ttf"


def style_for_font(doc, font_name, cache):
    """Create (once) a DXF text style for a PDF font; return its style name."""
    font_file = font_file_for(font_name)
    if font_file in cache:
        return cache[font_file]
    name = "S_" + re.sub(r"[^A-Za-z0-9_]", "_", font_file.rsplit(".", 1)[0])[:24]
    try:
        if name not in doc.styles:
            doc.styles.add(name, font=font_file)
    except Exception:
        name = "Standard"
    cache[font_file] = name
    return name


def build_glyph_drop(spans, pad=1.5, grid=20.0):
    """Return drop(rect): True for a stroke that is part of a glyph in a span.

    When a PDF draws its glyphs as stroke geometry *and* keeps a real text
    layer, emitting the text plus the glyph paths doubles every label. A glyph
    stroke either (a) fits *within* the text's cap box, or (b) is a small mark
    that pokes just above it -- the feet/inch primes (' ") and other superscript
    marks. Both are dropped. Boxes/circles/underlines drawn *around* a label are
    larger than a glyph and stay; real symbols sit outside any span and stay.
    """
    cells = {}
    for s in spans:
        x0, y0, x1, y1 = s["bbox"]
        sh = y1 - y0
        ey0 = y0 - 0.8 * sh  # also index the band above the cap box (ascenders)
        for gx in range(int(x0 // grid), int(x1 // grid) + 1):
            for gy in range(int(ey0 // grid), int(y1 // grid) + 1):
                cells.setdefault((gx, gy), []).append((x0, y0, x1, y1, sh))

    def drop(rect):
        rx0, ry0, rx1, ry1 = rect.x0, rect.y0, rect.x1, rect.y1
        cx, cy = (rx0 + rx1) / 2, (ry0 + ry1) / 2
        rw, rh = rx1 - rx0, ry1 - ry0
        for x0, y0, x1, y1, sh in cells.get((int(cx // grid),
                                             int(cy // grid)), ()):
            # (a) glyph fully inside the span's cap box
            if (x0 - pad <= rx0 and rx1 <= x1 + pad
                    and y0 - pad <= ry0 and ry1 <= y1 + pad):
                return True
            # (b) tiny prime/quote/superscript mark above-or-in the cap box,
            # horizontally inside the span (boxes/circles/underlines are bigger)
            if (rw < 0.55 * sh and rh < 0.85 * sh
                    and x0 - pad <= cx <= x1 + pad
                    and y0 - 0.85 * sh <= cy <= y1 + pad):
                return True
        return False

    return drop


def convert_page(page, out_path, text_mode="auto", white_black_lines=True):
    """Convert one page to DXF.

    white_black_lines: when True, pure-black (0x000000) strokes are emitted as
    AutoCAD color index 7 instead of a fixed black RGB. ACI 7 shows white on a
    dark model-space background and prints black on white paper. Non-black
    colors are left untouched.
    """
    H = page.rect.height  # for Y flip (PDF: y-down, DXF: y-up)

    def P(pt):
        # accepts fitz.Point or (x, y)
        x, y = (pt.x, pt.y) if hasattr(pt, "x") else (pt[0], pt[1])
        return (x, H - y)

    doc = ezdxf.new("R2018", setup=True)
    # Keep lineweight data on the entities (faithful when plotted) but do NOT
    # force on-screen lineweight display, which makes thin PDF hairlines look
    # noticeably thicker than the original in the CAD viewer.
    doc.header["$LWDISPLAY"] = 0
    msp = doc.modelspace()
    lt_cache = {}
    style_cache = {}

    n_poly = n_spline = n_hatch = n_text = n_dropped = 0

    # ---- decide text handling up front -------------------------------------
    # The drawings loop needs to know whether to drop the glyph paths, so
    # resolve text emission before iterating the paths.
    td = page.get_text("dict")
    # The writing direction lives on the line, not the span -- attach it so each
    # span knows its rotation (vertical / angled dimension labels etc.).
    spans = []
    for b in td.get("blocks", []):
        for ln in b.get("lines", []):
            d = ln.get("dir", (1.0, 0.0))
            for s in ln.get("spans", []):
                if s["text"].strip():
                    s["_dir"] = d
                    spans.append(s)
    glyphs_outlined = text_is_outlined(page, spans) if spans else False
    if text_mode == "always":
        emit_text = bool(spans)
    elif text_mode == "never":
        emit_text = False
    else:  # auto: emit real text whenever the page has a text layer
        emit_text = bool(spans)
    # When we emit text AND the glyphs are also drawn as geometry, drop those
    # glyph paths so each label is a single, correctly-sized TEXT (no doubling).
    # Spans with an unrecoverable glyph (a "?" the PDF font has no Unicode for --
    # typically a fraction or diameter mark) are excluded: we keep their real
    # vector outline instead of emitting a wrong "?" character.
    drop_spans = [s for s in spans if not _has_unrecoverable(s["text"])]
    glyph_drop = (build_glyph_drop(drop_spans)
                  if emit_text and glyphs_outlined else None)

    # ---- vector paths ----
    for d in page.get_drawings():
        # Only stroked paths are dropped as glyph outlines; filled paths (e.g.
        # solid arrowheads/symbols) are real geometry and must be kept.
        if (glyph_drop is not None and d["type"] == "s"
                and glyph_drop(d["rect"])):
            n_dropped += 1
            continue  # glyph outline duplicated by the real text layer
        is_fill = d["type"] in ("f", "fs")
        is_stroke = d["type"] in ("s", "fs")
        subpaths = build_subpaths(d["items"], P, bool(d.get("closePath")))
        if not subpaths:
            continue

        if is_stroke:
            rgb = rgb_to_int(d.get("color"))
            attribs = {"layer": layer_for_color(doc, rgb)}
            attribs.update(color_attribs(rgb, white_black_lines))
            lw = snap_lineweight(d.get("width"))
            if lw is not None:
                attribs["lineweight"] = lw
            lt = linetype_for_dashes(doc, d.get("dashes"), lt_cache)
            if lt:
                attribs["linetype"] = lt
            straight = [sp for sp in subpaths if not sp.has_curves]
            curved = [sp for sp in subpaths if sp.has_curves]
            if straight:
                n_poly += len(epath.render_lwpolylines(
                    msp, straight, dxfattribs=dict(attribs)))
            if curved:
                n_spline += len(epath.render_splines_and_polylines(
                    msp, curved, dxfattribs=dict(attribs)))

        if is_fill:
            rgb = rgb_to_int(d.get("fill"))
            attribs = {"layer": layer_for_color(doc, rgb)}
            # same black->ACI 7 rule as strokes so black arrows/fills stay
            # visible on a dark model background (and print black on paper)
            attribs.update(color_attribs(rgb, white_black_lines))
            try:
                n_hatch += len(epath.render_hatches(
                    msp, subpaths, dxfattribs=attribs))
            except Exception as e:
                print(f"  ! hatch skipped: {e}")

    # ---- text ----
    # Emit each span as a plain left/baseline TEXT with an explicit rotation
    # angle. This is the most portable placement (FIT/aligned text renders
    # inconsistently in some viewers). Borderless tables pad their columns with
    # spaces; keeping the span whole (with its leading spaces) plus a uniform,
    # measured glyph height lets the fixed-pitch font line the columns up.
    if emit_text and "TEXT" not in doc.layers:
        doc.layers.add("TEXT")
    if emit_text:
        raw = page.get_text("rawdict")
        for b in raw.get("blocks", []):
            for ln in b.get("lines", []):
                dx, dy = ln.get("dir", (1.0, 0.0))
                ang = math.degrees(math.atan2(-dy, dx))  # PDF y-down -> DXF y-up
                for span in ln.get("spans", []):
                    chars = span.get("chars", [])
                    # keep leading spaces (column offset), drop trailing ones
                    full = "".join(c["c"] for c in chars)
                    # an unmapped glyph ("?") -> leave its real outline in place
                    # (kept above) and emit no text, so we don't print a wrong "?"
                    if _has_unrecoverable(full):
                        continue
                    text = sanitize_text(full.rstrip())
                    nkeep = len(full.rstrip())
                    if not text.strip() or nkeep == 0:
                        continue
                    # Real glyph height (perpendicular to the writing direction).
                    # PyMuPDF's reported "size" is unreliable on these drawings
                    # -- it varies row to row while the glyphs are a constant
                    # height -- so size-based heights make the text look ragged.
                    ghs = [abs((c["bbox"][2] - c["bbox"][0]) * dy)
                           + abs((c["bbox"][3] - c["bbox"][1]) * dx)
                           for c in chars[:nkeep] if not c["c"].isspace()]
                    height = max(max(ghs) * GLYPH_CAP_RATIO if ghs else
                                 span["size"] * CAP_HEIGHT_RATIO, 0.1)
                    attribs = {"layer": "TEXT", "height": height,
                               "width": TEXT_WIDTH_FACTOR,
                               "style": style_for_font(doc, span.get("font"),
                                                        style_cache)}
                    if abs(ang) > 1e-6:
                        attribs["rotation"] = ang
                    rgb = span.get("color")
                    rgb = (rgb & 0xFFFFFF) if isinstance(rgb, int) else None
                    attribs.update(color_attribs(rgb, white_black_lines))
                    t = msp.add_text(text, dxfattribs=attribs)
                    t.set_placement(P(chars[0]["origin"]))  # left / baseline
                    n_text += 1

    # ---- images: intentionally ignored ----

    doc.saveas(out_path)
    print(f"Saved {out_path}")
    print(f"  polylines={n_poly} splines/polys={n_spline} "
          f"hatches={n_hatch} text={n_text} glyph-paths-dropped={n_dropped} "
          f"(images ignored)")


def convert(pdf_path, page_index, out_path, text_mode="auto",
            white_black_lines=True):
    """Convert a single page (0-based index) to one DXF file."""
    pdf = fitz.open(pdf_path)
    convert_page(pdf[page_index], out_path, text_mode, white_black_lines)


def convert_all(pdf_path, out_template=None, text_mode="auto",
                white_black_lines=True):
    """Convert every page to its own DXF file.

    out_template may contain '{page}' (1-based). Without it, '_p{page}' is
    inserted before the .dxf extension. Defaults to the PDF's base name.
    """
    pdf = fitz.open(pdf_path)
    if out_template is None:
        base = os.path.splitext(os.path.basename(pdf_path))[0]
        out_template = f"{base}_p{{page}}.dxf"
    elif "{page}" not in out_template:
        root, ext = os.path.splitext(out_template)
        out_template = f"{root}_p{{page}}{ext or '.dxf'}"
    n = pdf.page_count
    for i in range(n):
        out_path = out_template.format(page=i + 1)
        print(f"[{i + 1}/{n}]")
        convert_page(pdf[i], out_path, text_mode, white_black_lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--page", type=int, default=1, help="1-based page number")
    ap.add_argument("--all", action="store_true",
                    help="convert every page to its own DXF file")
    ap.add_argument("--out", default=None,
                    help="output path; with --all may contain '{page}'")
    ap.add_argument("--text", choices=["auto", "always", "never"],
                    default="auto",
                    help="text emission mode (default: auto)")
    ap.add_argument("--keep-black", action="store_true",
                    help="keep pure-black strokes black instead of mapping "
                         "them to ACI color 7 (white on dark background)")
    args = ap.parse_args()
    white = not args.keep_black
    if args.all:
        convert_all(args.pdf, args.out, text_mode=args.text,
                    white_black_lines=white)
    else:
        out = args.out or f"page{args.page}.dxf"
        convert(args.pdf, args.page - 1, out, text_mode=args.text,
                white_black_lines=white)
