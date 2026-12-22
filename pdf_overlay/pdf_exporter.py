from __future__ import annotations

import io
import math
import re
from typing import Callable, List, Optional, Tuple

import pymupdf as fitz  # PyMuPDF

from PIL import Image, ImageDraw

from .models import DimensionItem, LayerModel, PT_PER_MM, TextNoteItem, hex_to_rgb_norm
from .pdf_engine import (
    PDFDocumentManager,
    ink_mask_to_indexed_png_image,
    recolor_rgb_on_white,
    rgb_to_ink_gray,
    transform_image_to_sheet,
)

ProgressCallback = Optional[Callable[[int, int, str], None]]
CancelCheck = Optional[Callable[[], bool]]


class ExportCancelledError(Exception):
    """Raised when the user cancels a running PDF export."""


def _strip_oc_bdc_emc(stream_bytes: bytes) -> bytes:
    """
    Safely remove `/OC /Name BDC` ... matching `EMC` wrappers from a PDF content stream
    while preserving all other marked-content pairs (`BMC`/`BDC`...`EMC`).
    """
    text = stream_bytes.decode("latin1")
    # Tokenize marked content markers only
    pattern = re.compile(
        r"(/OC\s+(?:/\S+|<<.*?>>)\s+BDC)|(/\S+\s+(?:/\S+|<<.*?>>)\s+BDC)|(/\S+\s+BMC)|(\bEMC\b)",
        re.DOTALL,
    )
    out_parts: List[str] = []
    stack: List[bool] = []  # True if this marked-content frame was an /OC frame to strip
    last_end = 0

    for m in pattern.finditer(text):
        out_parts.append(text[last_end : m.start()])
        if m.group(1) is not None:
            # /OC ... BDC -> strip it
            stack.append(True)
        elif m.group(2) is not None or m.group(3) is not None:
            # Other BDC / BMC -> keep it
            stack.append(False)
            out_parts.append(m.group(0))
        elif m.group(4) is not None:
            # EMC -> strip only if matching an /OC BDC
            if stack:
                was_oc = stack.pop()
                if not was_oc:
                    out_parts.append(m.group(0))
            else:
                out_parts.append(m.group(0))
        last_end = m.end()

    out_parts.append(text[last_end:])
    return "".join(out_parts).encode("latin1")


def _recolor_pdf_stream(
    stream_bytes: bytes, target_rgb: Tuple[float, float, float], boost: float = 1.4
) -> bytes:
    """
    Recolor stroke/fill color operators (G/g, RG/rg, K/k) in a cleaned PDF content stream
    so dark CAD lines take on target_rgb while white backgrounds/wipeouts stay white.
    """
    tr, tg, tb = target_rgb
    text = stream_bytes.decode("latin1")

    def map_gray(gray: float) -> Tuple[float, float, float]:
        gray = max(0.0, min(1.0, gray))
        if gray >= 0.96:
            return (1.0, 1.0, 1.0)
        ink = min(1.0, (1.0 - gray) * boost)
        return (
            1.0 - ink * (1.0 - tr),
            1.0 - ink * (1.0 - tg),
            1.0 - ink * (1.0 - tb),
        )

    num = r"[-+]?(?:\d+\.?\d*|\.\d+)"

    # 1. CMYK: c m y k K / k
    pat_cmyk = re.compile(rf"(?<![\w.])({num})\s+({num})\s+({num})\s+({num})\s+([Kk])(?![\w.])")

    def repl_cmyk(m: re.Match) -> str:
        c, mg, y, k = float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4))
        r = (1.0 - c) * (1.0 - k)
        g = (1.0 - mg) * (1.0 - k)
        b = (1.0 - y) * (1.0 - k)
        gray = 0.299 * r + 0.587 * g + 0.114 * b
        nr, ng, nb = map_gray(gray)
        op = "RG" if m.group(5) == "K" else "rg"
        return f"{nr:.4f} {ng:.4f} {nb:.4f} {op}"

    # 2. RGB: r g b RG / rg
    pat_rgb = re.compile(rf"(?<![\w.])({num})\s+({num})\s+({num})\s+(RG|rg)(?![\w.])")

    def repl_rgb(m: re.Match) -> str:
        r, g, b = float(m.group(1)), float(m.group(2)), float(m.group(3))
        gray = 0.299 * r + 0.587 * g + 0.114 * b
        nr, ng, nb = map_gray(gray)
        return f"{nr:.4f} {ng:.4f} {nb:.4f} {m.group(4)}"

    # 3. Gray: g G / g
    pat_gray = re.compile(rf"(?<![\w.])({num})\s+([Gg])(?![\w.])")

    def repl_gray(m: re.Match) -> str:
        gray = float(m.group(1))
        nr, ng, nb = map_gray(gray)
        op = "RG" if m.group(2) == "G" else "rg"
        return f"{nr:.4f} {ng:.4f} {nb:.4f} {op}"

    text = pat_cmyk.sub(repl_cmyk, text)
    text = pat_rgb.sub(repl_rgb, text)
    text = pat_gray.sub(repl_gray, text)

    # Set default stroke & fill color at stream start (in case CAD PDF relies on PDF default black 0 G / 0 g)
    header = f"{tr:.4f} {tg:.4f} {tb:.4f} RG {tr:.4f} {tg:.4f} {tb:.4f} rg\n"
    return (header + text).encode("latin1")


def _prepare_clean_single_page_doc(
    src_doc: fitz.Document,
    page_num: int,
    recolor_hex: Optional[str],
    enhance_thin_lines: bool,
) -> fitz.Document:
    """
    Create a normalized single-page in-memory PDF where:
    1. ALL original source OCG layers are stripped (flattened into 1 uniform vector layer).
    2. Source page /Rotate (90/180/270) and non-zero CropBox/MediaBox origin are baked
       into a clean 0°-rotated, (0, 0)-origin visual coordinate page so Vector OCG
       export ALWAYS matches the preview orientation & position pixel-for-pixel!
    3. Vector strokes/fills are optionally recolored.
    """
    tmp_doc = fitz.open()
    tmp_doc.insert_pdf(src_doc, from_page=page_num, to_page=page_num)

    # Remove document-level OCProperties
    cat = tmp_doc.pdf_catalog()
    try:
        tmp_doc.xref_set_key(cat, "OCProperties", "null")
    except Exception:
        pass

    page = tmp_doc[0]

    # Bake /Rotate (90/180/270) directly into vector content stream & reset /Rotate to 0
    # so Vector OCG export ALWAYS matches preview orientation pixel-for-pixel!
    if int(page.rotation) % 360 != 0:
        try:
            page.remove_rotation()
        except Exception:
            pass

    visual_w = float(page.rect.width)
    visual_h = float(page.rect.height)

    try:
        page.clean_contents(sanitize=True)
    except Exception:
        pass

    target_rgb = hex_to_rgb_norm(recolor_hex) if recolor_hex else None
    boost = 1.45 if enhance_thin_lines else 1.0

    # Strip /OC keys on all objects and clean/recolor page & Form XObject streams
    xref_len = tmp_doc.xref_length()
    for xref in range(1, xref_len):
        try:
            subtype = tmp_doc.xref_get_key(xref, "Subtype")
            if tmp_doc.xref_get_key(xref, "OC")[0] != "null":
                tmp_doc.xref_set_key(xref, "OC", "null")

            if subtype[1] == "/Form" and tmp_doc.xref_is_stream(xref):
                raw = tmp_doc.xref_stream(xref)
                if raw:
                    cleaned = _strip_oc_bdc_emc(raw)
                    if target_rgb is not None:
                        cleaned = _recolor_pdf_stream(cleaned, target_rgb, boost=boost)
                    tmp_doc.update_stream(xref, cleaned)
        except Exception:
            continue

    for c_xref in page.get_contents():
        try:
            raw = tmp_doc.xref_stream(c_xref)
            if raw:
                cleaned = _strip_oc_bdc_emc(raw)
                if target_rgb is not None:
                    cleaned = _recolor_pdf_stream(cleaned, target_rgb, boost=boost)
                tmp_doc.update_stream(c_xref, cleaned)
        except Exception:
            continue

    # Also normalize any non-zero MediaBox/CropBox origin onto (0, 0, visual_w, visual_h)
    needs_box_norm = (
        abs(float(page.mediabox.x0)) > 1e-3
        or abs(float(page.mediabox.y0)) > 1e-3
        or abs(float(page.cropbox.x0)) > 1e-3
        or abs(float(page.cropbox.y0)) > 1e-3
    )
    if needs_box_norm:
        norm_doc = fitz.open()
        norm_page = norm_doc.new_page(width=visual_w, height=visual_h)
        norm_page.show_pdf_page(
            fitz.Rect(0, 0, visual_w, visual_h),
            tmp_doc,
            0,
            keep_proportion=False,
        )
        tmp_doc.close()
        return norm_doc

    return tmp_doc


def _register_extgstate(
    out_doc: fitz.Document,
    out_page: fitz.Page,
    gs_name: str,
    blend_mode: str,
    opacity: float,
) -> None:
    """Add an /ExtGState with /BM /Multiply or /Darken and opacity to out_page resources."""
    bm_pdf = "/Multiply" if blend_mode.lower() == "multiply" else "/Darken"
    op = max(0.05, min(1.0, opacity))
    gs_xref = out_doc.get_new_xref()
    out_doc.update_object(
        gs_xref,
        f"<< /Type /ExtGState /BM {bm_pdf} /ca {op:.4f} /CA {op:.4f} /AIS false >>",
    )

    page_xref = out_page.xref
    # Ensure /Resources exists and add /ExtGState entry
    res_type, res_val = out_doc.xref_get_key(page_xref, "Resources")
    if res_type == "xref":
        res_xref = int(res_val.split()[0])
        out_doc.xref_set_key(res_xref, f"ExtGState/{gs_name}", f"{gs_xref} 0 R")
    else:
        out_doc.xref_set_key(page_xref, f"Resources/ExtGState/{gs_name}", f"{gs_xref} 0 R")


def _register_oc_property(
    out_doc: fitz.Document,
    out_page: fitz.Page,
    prop_name: str,
    ocg_xref: int,
) -> None:
    """Register an OCG xref inside out_page /Resources/Properties for nested /OC BDC marking."""
    page_xref = out_page.xref
    res_type, res_val = out_doc.xref_get_key(page_xref, "Resources")
    if res_type == "xref":
        res_xref = int(res_val.split()[0])
        p_type, p_val = out_doc.xref_get_key(res_xref, "Properties")
        if p_type == "xref":
            out_doc.xref_set_key(int(p_val.split()[0]), prop_name, f"{ocg_xref} 0 R")
        else:
            out_doc.xref_set_key(res_xref, f"Properties/{prop_name}", f"{ocg_xref} 0 R")
    else:
        p_type, p_val = out_doc.xref_get_key(page_xref, "Resources/Properties")
        if p_type == "xref":
            out_doc.xref_set_key(int(p_val.split()[0]), prop_name, f"{ocg_xref} 0 R")
        else:
            out_doc.xref_set_key(page_xref, f"Resources/Properties/{prop_name}", f"{ocg_xref} 0 R")


def _draw_dimensions_on_pdf(
    out_doc: fitz.Document,
    out_page: fitz.Page,
    dimensions: List[DimensionItem],
    ref_drawing_scale: float,
    ocg_name: str = "Dimensions",
    on: bool = True,
    parent_ocg: Optional[int] = None,
) -> Optional[int]:
    """
    Export PDF-XChange-style dimensions onto a toggleable OCG layer.
    When `parent_ocg` is provided, wraps all emitted dimension content streams in an outer
    `/OC /Parent BDC ... EMC` block so turning off the parent PDF layer hides child dims
    in every PDF renderer (MuPDF, PDF-XChange, Adobe Acrobat, Foxit, Bluebeam).
    Returns the created OCG xref.
    """
    if not dimensions:
        return None

    dim_ocg = out_doc.add_ocg(ocg_name, on=on)
    content_oc = dim_ocg
    before_contents = set(out_page.get_contents()) if parent_ocg is not None else set()

    for dim in dimensions:
        rgb = hex_to_rgb_norm(dim.color)
        lw = max(0.15, float(dim.line_width))
        fs = max(1.0, float(dim.font_size))
        label = dim.format_value(ref_drawing_scale)

        shape = out_page.new_shape()

        if dim.kind == "distance" and len(dim.points) >= 2:
            p1 = fitz.Point(dim.points[0][0], dim.points[0][1])
            p2 = fitz.Point(dim.points[1][0], dim.points[1][1])
            dx = p2.x - p1.x
            dy = p2.y - p1.y
            length = math.hypot(dx, dy)
            if length < 1e-3:
                continue
            ux, uy = dx / length, dy / length
            nx, ny = -uy, ux  # perpendicular unit vector

            off = dim.offset_pt
            sign = 1.0 if off >= 0 else -1.0
            gap = min(3.0, max(0.8, fs * 0.45)) * sign
            overshoot = min(4.0, max(1.2, fs * 0.6)) * sign

            d1 = fitz.Point(p1.x + nx * off, p1.y + ny * off)
            d2 = fitz.Point(p2.x + nx * off, p2.y + ny * off)

            # Extension lines (if offset is non-trivial)
            if abs(off) > abs(gap) + 0.5:
                e1_start = fitz.Point(p1.x + nx * gap, p1.y + ny * gap)
                e1_end = fitz.Point(d1.x + nx * overshoot, d1.y + ny * overshoot)
                e2_start = fitz.Point(p2.x + nx * gap, p2.y + ny * gap)
                e2_end = fitz.Point(d2.x + nx * overshoot, d2.y + ny * overshoot)
                shape.draw_line(e1_start, e1_end)
                shape.draw_line(e2_start, e2_end)

            # Subtle anchor dots at exact measured points p1, p2
            if abs(off) > 0.5:
                dot_r = max(0.4, lw * 0.95)
                dot_shape = out_page.new_shape()
                dot_shape.draw_circle(p1, dot_r)
                dot_shape.draw_circle(p2, dot_r)
                dot_shape.finish(color=None, fill=rgb, oc=content_oc)
                dot_shape.commit()

            # Dimension line
            shape.draw_line(d1, d2)

            # End ticks or arrows scaled proportionally to BOTH font_size and line_width!
            tick_sz = max(0.8, fs * 0.42, lw * 3.0)
            if dim.tick_style == "arrow":
                aw = max(tick_sz * 1.45, lw * 5.2)
                ah = max(tick_sz * 0.45, lw * 1.9)
                # Arrow at d1 pointing toward d1
                a1 = [
                    d1,
                    fitz.Point(d1.x + ux * aw + nx * ah, d1.y + uy * aw + ny * ah),
                    fitz.Point(d1.x + ux * aw - nx * ah, d1.y + uy * aw - ny * ah),
                ]
                a2 = [
                    d2,
                    fitz.Point(d2.x - ux * aw + nx * ah, d2.y - uy * aw + ny * ah),
                    fitz.Point(d2.x - ux * aw - nx * ah, d2.y - uy * aw - ny * ah),
                ]
                shape.draw_polyline(a1)
                shape.finish(color=rgb, fill=rgb, width=lw * 0.3, closePath=True, oc=content_oc)
                shape.draw_polyline(a2)
                shape.finish(color=rgb, fill=rgb, width=lw * 0.3, closePath=True, oc=content_oc)
            else:
                # Architectural 45-degree slash tick
                tx = (ux + nx) * 0.7071 * tick_sz
                ty = (uy + ny) * 0.7071 * tick_sz
                shape.draw_line(
                    fitz.Point(d1.x - tx, d1.y - ty),
                    fitz.Point(d1.x + tx, d1.y + ty),
                )
                shape.draw_line(
                    fitz.Point(d2.x - tx, d2.y - ty),
                    fitz.Point(d2.x + tx, d2.y + ty),
                )

            shape.finish(color=rgb, width=lw, oc=content_oc)
            shape.commit()

            # Label with white background pill at midpoint
            mid = fitz.Point((d1.x + d2.x) * 0.5, (d1.y + d2.y) * 0.5)
            # Offset label slightly away from dim line
            lbl_pos = fitz.Point(mid.x + nx * (fs * 0.55), mid.y + ny * (fs * 0.55))
            text_w = fitz.get_text_length(label, fontname="helv", fontsize=fs)
            pad_x, pad_y = 2.5, 1.5
            bg_rect = fitz.Rect(
                lbl_pos.x - text_w * 0.5 - pad_x,
                lbl_pos.y - fs * 0.65 - pad_y,
                lbl_pos.x + text_w * 0.5 + pad_x,
                lbl_pos.y + fs * 0.35 + pad_y,
            )
            bg_shape = out_page.new_shape()
            bg_shape.draw_rect(bg_rect)
            bg_shape.finish(color=None, fill=(1, 1, 1), fill_opacity=0.88, oc=content_oc)
            bg_shape.commit()

            out_page.insert_text(
                fitz.Point(lbl_pos.x - text_w * 0.5, lbl_pos.y + fs * 0.15),
                label,
                fontsize=fs,
                fontname="helv",
                color=rgb,
                oc=content_oc,
            )

        elif dim.kind == "perimeter" and len(dim.points) >= 2:
            pts = [fitz.Point(x, y) for x, y in dim.points]
            shape.draw_polyline(pts)
            for pt in pts:
                shape.draw_circle(pt, max(1.8, lw * 1.8))
            shape.finish(color=rgb, width=lw, oc=content_oc)
            shape.commit()

            # Place total label near the last point
            anchor = pts[-1]
            lbl = f"P = {label}"
            text_w = fitz.get_text_length(lbl, fontname="helv", fontsize=fs)
            bg_rect = fitz.Rect(anchor.x + 4, anchor.y - fs - 3, anchor.x + text_w + 10, anchor.y + 3)
            bg_shape = out_page.new_shape()
            bg_shape.draw_rect(bg_rect)
            bg_shape.finish(color=rgb, fill=(1, 1, 1), fill_opacity=0.9, width=0.5, oc=content_oc)
            bg_shape.commit()
            out_page.insert_text(
                fitz.Point(anchor.x + 7, anchor.y - 2),
                lbl,
                fontsize=fs,
                fontname="helv",
                color=rgb,
                oc=content_oc,
            )

        elif dim.kind == "area" and len(dim.points) >= 3:
            pts = [fitz.Point(x, y) for x, y in dim.points]
            shape.draw_polyline(pts)
            shape.finish(color=rgb, fill=rgb, fill_opacity=0.14, width=lw, closePath=True, oc=content_oc)
            shape.commit()

            cx = sum(p.x for p in pts) / len(pts)
            cy = sum(p.y for p in pts) / len(pts)
            lbl = f"A = {label}"
            text_w = fitz.get_text_length(lbl, fontname="helv", fontsize=fs)
            bg_rect = fitz.Rect(
                cx - text_w * 0.5 - 4,
                cy - fs * 0.7 - 2,
                cx + text_w * 0.5 + 4,
                cy + fs * 0.35 + 2,
            )
            bg_shape = out_page.new_shape()
            bg_shape.draw_rect(bg_rect)
            bg_shape.finish(color=rgb, fill=(1, 1, 1), fill_opacity=0.9, width=0.5, oc=content_oc)
            bg_shape.commit()
            out_page.insert_text(
                fitz.Point(cx - text_w * 0.5, cy + fs * 0.15),
                lbl,
                fontsize=fs,
                fontname="helv",
                color=rgb,
                oc=content_oc,
            )

    if parent_ocg is not None:
        prop_name = f"OC_P{parent_ocg}"
        _register_oc_property(out_doc, out_page, prop_name, parent_ocg)
        prefix = f"/OC /{prop_name} BDC\n".encode("latin1")
        for c_xref in out_page.get_contents():
            if c_xref not in before_contents:
                raw = out_doc.xref_stream(c_xref)
                out_doc.update_stream(c_xref, prefix + raw + b"\nEMC\n")

    return dim_ocg


def _resolve_windows_font_file(font_family: str, bold: bool = False, italic: bool = False) -> Optional[str]:
    """Find lightweight Windows TrueType font file (defaults to Arial) for crisp Unicode PDF embedding."""
    import os

    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    fam = font_family.strip().lower()

    # Map common architectural Windows fonts (normal, bold, italic, bold_italic)
    font_map = {
        "arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
        "segoe ui": ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
        "calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
        "tahoma": ("tahoma.ttf", "tahomabd.ttf", "tahoma.ttf", "tahomabd.ttf"),
        "verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf"),
        "consolas": ("consola.ttf", "consolab.ttf", "consolai.ttf", "consolaz.ttf"),
        "times new roman": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
        "courier new": ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    }

    style_idx = (1 if bold else 0) + (2 if italic else 0)
    candidates = font_map.get(fam, font_map["arial"])
    for fname in (candidates[style_idx], candidates[0], font_map["arial"][style_idx], "arial.ttf"):
        full = os.path.join(fonts_dir, fname)
        if os.path.exists(full):
            return full
    return None


def _draw_text_notes_on_pdf(
    out_doc: fitz.Document,
    out_page: fitz.Page,
    text_notes: List[TextNoteItem],
) -> Optional[int]:
    """Export Quick Text notes onto a dedicated toggleable 'Text Notes' OCG layer."""
    if not text_notes:
        return None

    note_ocg = out_doc.add_ocg("Text Notes", on=True)
    registered_fonts: dict[str, Tuple[str, fitz.Font]] = {}

    for idx, note in enumerate(text_notes):
        lines = note.text.splitlines() or [""]
        fs = max(1.0, float(note.font_size))
        line_h = fs * 1.28

        # Resolve & subset-embed Arial (or chosen Windows TTF font) for lightweight crisp Unicode
        font_file = _resolve_windows_font_file(note.font_family, note.bold, note.italic)
        font_key = font_file or "helv"
        if font_key not in registered_fonts:
            if font_file:
                fname = f"FNote{len(registered_fonts)}"
                out_page.insert_font(fontname=fname, fontfile=font_file)
                registered_fonts[font_key] = (fname, fitz.Font(fontfile=font_file))
            else:
                registered_fonts[font_key] = ("helv", fitz.Font("helv"))
        pdf_fontname, font_obj = registered_fonts[font_key]

        max_w = max((font_obj.text_length(ln, fontsize=fs) for ln in lines), default=fs * 2.0)
        total_h = line_h * len(lines)
        pad_x = max(1.5, fs * 0.45)
        pad_y = max(1.0, fs * 0.30)

        box = fitz.Rect(
            note.x_pt,
            note.y_pt,
            note.x_pt + max_w + pad_x * 2,
            note.y_pt + total_h + pad_y * 2,
        )

        # Draw background fill and/or boundary border
        if note.fill_background or note.show_border:
            sh = out_page.new_shape()
            sh.draw_rect(box)
            fill_rgb = hex_to_rgb_norm(note.bg_color) if note.fill_background else None
            fill_op = max(0.05, min(1.0, note.bg_opacity / 100.0)) if note.fill_background else 1.0
            stroke_rgb = hex_to_rgb_norm(note.border_color) if note.show_border else None
            stroke_w = max(0.15, float(note.border_width)) if note.show_border else 0.0
            sh.finish(
                color=stroke_rgb,
                fill=fill_rgb,
                fill_opacity=fill_op,
                width=stroke_w,
                oc=note_ocg,
            )
            sh.commit()

        # Draw each line of text
        txt_rgb = hex_to_rgb_norm(note.text_color)
        for li, ln in enumerate(lines):
            if not ln:
                continue
            baseline_y = note.y_pt + pad_y + (li + 1) * line_h - fs * 0.25
            out_page.insert_text(
                fitz.Point(note.x_pt + pad_x, baseline_y),
                ln,
                fontsize=fs,
                fontname=pdf_fontname,
                color=txt_rgb,
                oc=note_ocg,
            )

    return note_ocg


def _set_ocg_order(out_doc: fitz.Document, order_array_str: str) -> None:
    """Set /OCProperties/D/Order so child Dim OCG layers nest cleanly inside their parent PDF OCG."""
    cat = out_doc.pdf_catalog()
    ocp_type, ocp_val = out_doc.xref_get_key(cat, "OCProperties")
    if ocp_type == "xref":
        ocp_xref = int(ocp_val.split()[0])
        d_type, d_val = out_doc.xref_get_key(ocp_xref, "D")
        if d_type == "xref":
            out_doc.xref_set_key(int(d_val.split()[0]), "Order", order_array_str)
        else:
            out_doc.xref_set_key(ocp_xref, "D/Order", order_array_str)
    elif ocp_type == "dict":
        out_doc.xref_set_key(cat, "OCProperties/D/Order", order_array_str)


def export_layered_pdf(
    output_path: str,
    layers: List[LayerModel],
    dimensions: List[DimensionItem],
    doc_manager: PDFDocumentManager,
    export_mode: str = "raster_ocg",  # "raster_ocg" or "vector_ocg"
    dpi: int = 300,
    blend_mode: str = "multiply",
    enhance_thin_lines: bool = True,
    include_hidden_layers: bool = False,
    export_dimensions: bool = True,
    text_notes: Optional[List[TextNoteItem]] = None,
    progress_cb: ProgressCallback = None,
    cancel_check: CancelCheck = None,
) -> Tuple[int, float, float]:
    """
    Export overlaid architectural PDF where EVERY imported PDF becomes ONE clean
    toggleable PDF Layer (OCG / Optional Content Group), compatible with Adobe Acrobat,
    PDF-XChange Editor, Foxit, Bluebeam, Chrome/Edge, etc.

    Dimensions anchored to a single PDF layer are exported as a nested child OCG sub-layer
    inside that PDF layer (and hide automatically when the parent layer is turned off).
    Unanchored/sheet-level dimensions are exported onto a top-level 'Dimensions' OCG layer.

    All original messy CAD OCG layers inside source PDFs are completely stripped/flattened.

    Returns: (exported_layer_count, sheet_width_mm, sheet_height_mm)
    """
    if not layers:
        raise ValueError("No layers loaded to export.")

    ref_layer = next((l for l in layers if l.is_reference), layers[0])
    ref_scale = ref_layer.drawing_scale
    sheet_w_pt = ref_layer.page_width_pt
    sheet_h_pt = ref_layer.page_height_pt

    layers_by_id = {l.id: l for l in layers}
    for dim in dimensions:
        dim.sync_from_layers(layers_by_id, ref_scale)

    target_layers = layers if include_hidden_layers else [l for l in layers if l.visible]
    if not target_layers:
        raise ValueError("No visible layers selected for export.")

    out_doc = fitz.open()
    out_page = out_doc.new_page(width=sheet_w_pt, height=sheet_h_pt)

    # Solid white paper background (outside any OCG, always visible)
    bg = out_page.new_shape()
    bg.draw_rect(fitz.Rect(0, 0, sheet_w_pt, sheet_h_pt))
    bg.finish(color=None, fill=(1.0, 1.0, 1.0))
    bg.commit()

    total_steps = len(target_layers) + 1
    exported_count = 0
    exported_layer_entries: List[Tuple[LayerModel, int, str]] = []

    for idx, layer in enumerate(target_layers):
        if cancel_check and cancel_check():
            out_doc.close()
            raise ExportCancelledError("Export cancelled by user.")
        if progress_cb:
            progress_cb(idx, total_steps, f"Exporting layer ({idx + 1}/{len(target_layers)}): {layer.layer_name}")

        eff_scale = layer.effective_scale(ref_scale)
        dx_pt = layer.dx_mm * PT_PER_MM
        dy_pt = layer.dy_mm * PT_PER_MM

        # Create 1 clean OCG Layer for this PDF
        ocg_name = layer.layer_name.strip() or layer.base_name
        ocg_xref = out_doc.add_ocg(ocg_name, on=layer.visible)

        gs_name = f"GS_L{idx}"
        # For raster mode, opacity is already baked into alpha channel, so ExtGState ca=1.0
        # For vector mode, ExtGState carries layer opacity directly!
        gs_op = 1.0 if export_mode == "raster_ocg" else (layer.opacity / 100.0)
        _register_extgstate(out_doc, out_page, gs_name, blend_mode, gs_op)

        if export_mode == "vector_ocg":
            src_doc = doc_manager.open_document(layer.file_path)
            recolor_hex = None if layer.keep_original_color else layer.color
            clean_doc = _prepare_clean_single_page_doc(
                src_doc, layer.page_num, recolor_hex=recolor_hex, enhance_thin_lines=enhance_thin_lines
            )
            try:
                src_w = layer.page_width_pt
                src_h = layer.page_height_pt
                before_contents = list(out_page.get_contents())

                # Place at Y-up origin (0, 0) -> (src_w, src_h) so Form XObject has identity placement matrix
                out_page.show_pdf_page(
                    fitz.Rect(0, sheet_h_pt - src_h, src_w, sheet_h_pt),
                    clean_doc,
                    0,
                    oc=ocg_xref,
                    keep_proportion=False,
                    overlay=True,
                )

                after_contents = list(out_page.get_contents())
                new_xrefs = [x for x in after_contents if x not in before_contents]
                if new_xrefs:
                    c_xref = new_xrefs[-1]
                    raw_stream = out_doc.xref_stream(c_xref).decode("latin1")
                    # Find the Form XObject name (/fzFrm...) emitted by PyMuPDF (which carries /OC ocg_xref)
                    fm_match = re.search(r"(/\S+)\s+Do", raw_stream)
                    if fm_match:
                        fm_name = fm_match.group(1)

                        # Compute exact PDF Y-up affine transform matrix including Flip H/V, Scale, Rotation & dX/dY:
                        # lx = fx * x_u + ox;  ly = ky * y_u + oy_u
                        # X_u = (s*c*fx)*x_u + (-s*sn*ky)*y_u + (dx + s*(c*ox - sn*oy_u))
                        # Y_u = (-s*sn*fx)*x_u + (-s*c*ky)*y_u + (H_s - dy - s*(sn*ox + c*oy_u))
                        rad = math.radians(layer.rotation_deg)
                        c_val = math.cos(rad)
                        sn_val = math.sin(rad)
                        fx = -1.0 if layer.flip_h else 1.0
                        ox = src_w if layer.flip_h else 0.0
                        ky = 1.0 if layer.flip_v else -1.0
                        oy_u = 0.0 if layer.flip_v else src_h

                        a = eff_scale * c_val * fx
                        b = -eff_scale * sn_val * fx
                        c_m = -eff_scale * sn_val * ky
                        d = -eff_scale * c_val * ky
                        e = dx_pt + eff_scale * (c_val * ox - sn_val * oy_u)
                        f = sheet_h_pt - dy_pt - eff_scale * (sn_val * ox + c_val * oy_u)

                        clip_ops = ""
                        if layer.has_clip():
                            c_pts = layer.clip_polygon
                            c_lines = [f"{c_pts[0][0]:.4f} {src_h - c_pts[0][1]:.4f} m"]
                            for cpx, cpy in c_pts[1:]:
                                c_lines.append(f"{cpx:.4f} {src_h - cpy:.4f} l")
                            c_lines.append("h W n")
                            clip_ops = "\n".join(c_lines) + "\n"

                        new_stream = (
                            f"q\n"
                            f"/{gs_name} gs\n"
                            f"{a:.6f} {b:.6f} {c_m:.6f} {d:.6f} {e:.6f} {f:.6f} cm\n"
                            f"{clip_ops}"
                            f"{fm_name} Do\n"
                            f"Q\n"
                        ).encode("latin1")
                        out_doc.update_stream(c_xref, new_stream)
                    else:
                        wrapped = f"q /{gs_name} gs\n{raw_stream}\nQ\n".encode("latin1")
                        out_doc.update_stream(c_xref, wrapped)
                exported_count += 1
                exported_layer_entries.append((layer, ocg_xref, ocg_name))
            finally:
                clean_doc.close()
        else:
            # Lightweight Rasterized Uniform Single-Layer OCG (200-450 DPI)
            # Flattens ALL source CAD vectors/layers into 1 crisp compressed image per OCG layer.
            src_render_dpi = int(round(max(dpi, min(dpi * 1.4, dpi / max(0.35, min(1.0, eff_scale))))))
            # Cap extremely large canvases safely to avoid memory exhaustion on huge A0 sheets
            max_dim_pt = max(layer.page_width_pt, layer.page_height_pt)
            max_allowed_dpi = int((15000 * 72.0) / max(1.0, max_dim_pt))
            src_render_dpi = max(150, min(src_render_dpi, max_allowed_dpi, 600))

            rgb = doc_manager.render_page_rgb_array(
                layer.file_path, layer.page_num, dpi=src_render_dpi, use_cache=False
            )

            def _clip_local_pil(img: Image.Image, outside_fill) -> Image.Image:
                if not layer.has_clip():
                    return img
                sx_px = img.width / max(1e-6, layer.page_width_pt)
                sy_px = img.height / max(1e-6, layer.page_height_pt)
                px_poly = [(px * sx_px, py * sy_px) for px, py in layer.clip_polygon]
                mask = Image.new("L", img.size, 0)
                ImageDraw.Draw(mask).polygon(px_poly, fill=255)
                out_im = Image.new(img.mode, img.size, outside_fill)
                out_im.paste(img, mask=mask)
                return out_im

            buf = io.BytesIO()
            if layer.keep_original_color:
                # Preserve original colors on pure white bg (white vanishes under /BM /Multiply & /Darken)
                white_rgb = recolor_rgb_on_white(
                    rgb,
                    hex_color=layer.color,
                    opacity_pct=layer.opacity,
                    enhance_thin_lines=enhance_thin_lines,
                    keep_original_color=True,
                )
                src_pil = _clip_local_pil(Image.fromarray(white_rgb, mode="RGB"), (255, 255, 255))
                if layer.flip_h:
                    src_pil = src_pil.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                if layer.flip_v:
                    src_pil = src_pil.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                transformed = transform_image_to_sheet(
                    src_img=src_pil,
                    layer_dpi=src_render_dpi,
                    target_dpi=dpi,
                    sheet_w_pt=sheet_w_pt,
                    sheet_h_pt=sheet_h_pt,
                    eff_scale=eff_scale,
                    rotation_deg=layer.rotation_deg,
                    dx_pt=dx_pt,
                    dy_pt=dy_pt,
                    fillcolor=(255, 255, 255),
                )
                if transformed is None:
                    continue
                pil_img, rect_pt = transformed
                pil_img.save(buf, format="JPEG", quality=88, optimize=True)
            else:
                # 1-channel ink mask -> ultra-lightweight 16-shade Indexed PNG on white bg!
                # Zero JPEG ringing on thin CAD lines, 4x less RAM, 5x-12x smaller PDF size,
                # and white background is 100% transparent under PDF /BM /Multiply or /Darken!
                ink_u8 = rgb_to_ink_gray(
                    rgb,
                    opacity_pct=layer.opacity,
                    enhance_thin_lines=enhance_thin_lines,
                )
                ink_pil = _clip_local_pil(Image.fromarray(ink_u8, mode="L"), 0)
                if layer.flip_h:
                    ink_pil = ink_pil.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                if layer.flip_v:
                    ink_pil = ink_pil.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                transformed = transform_image_to_sheet(
                    src_img=ink_pil,
                    layer_dpi=src_render_dpi,
                    target_dpi=dpi,
                    sheet_w_pt=sheet_w_pt,
                    sheet_h_pt=sheet_h_pt,
                    eff_scale=eff_scale,
                    rotation_deg=layer.rotation_deg,
                    dx_pt=dx_pt,
                    dy_pt=dy_pt,
                    fillcolor=0,
                )
                if transformed is None:
                    continue
                ink_sheet_img, rect_pt = transformed
                p_img = ink_mask_to_indexed_png_image(ink_sheet_img, hex_color=layer.color, levels=16)
                p_img.save(buf, format="PNG", optimize=True, compress_level=9)

            img_bytes = buf.getvalue()

            before_contents = list(out_page.get_contents())
            out_page.insert_image(
                fitz.Rect(*rect_pt),
                stream=img_bytes,
                oc=ocg_xref,
                keep_proportion=False,
                overlay=True,
            )
            after_contents = list(out_page.get_contents())
            new_xrefs = [x for x in after_contents if x not in before_contents]
            if new_xrefs:
                c_xref = new_xrefs[-1]
                raw = out_doc.xref_stream(c_xref)
                wrapped = f"q /{gs_name} gs\n".encode("latin1") + raw + b"\nQ\n"
                out_doc.update_stream(c_xref, wrapped)
            exported_count += 1
            exported_layer_entries.append((layer, ocg_xref, ocg_name))
        if progress_cb:
            progress_cb(idx + 1, total_steps, f"Finished layer ({idx + 1}/{len(target_layers)}): {layer.layer_name}")

    if cancel_check and cancel_check():
        out_doc.close()
        raise ExportCancelledError("Export cancelled by user.")

    # Export Dimensions: layer-anchored dims become nested child OCGs inside their parent PDF layer;
    # unanchored / cross-layer dims export to the top-level 'Dimensions' OCG layer.
    child_dim_ocgs: dict[str, int] = {}
    global_dim_ocg: Optional[int] = None
    if export_dimensions and dimensions:
        if progress_cb:
            progress_cb(len(target_layers), total_steps, "Exporting Dimensions layer...")
        exported_layer_ids = {l.id for l, _, _ in exported_layer_entries}
        per_layer_dims: dict[str, List[DimensionItem]] = {}
        global_dims: List[DimensionItem] = []

        for dim in dimensions:
            if not include_hidden_layers and not dim.is_visible_for_layers(layers_by_id):
                continue
            owner = dim.owner_layer_id()
            if owner is not None and owner in exported_layer_ids:
                per_layer_dims.setdefault(owner, []).append(dim)
            else:
                global_dims.append(dim)

        for layer, parent_ocg, ocg_name in exported_layer_entries:
            ldims = per_layer_dims.get(layer.id)
            if not ldims:
                continue
            c_ocg = _draw_dimensions_on_pdf(
                out_doc,
                out_page,
                ldims,
                ref_scale,
                ocg_name=f"{ocg_name} - Dim",
                on=(layer.visible and layer.dim_visible),
                parent_ocg=parent_ocg,
            )
            if c_ocg is not None:
                child_dim_ocgs[layer.id] = c_ocg

        if global_dims:
            global_dim_ocg = _draw_dimensions_on_pdf(
                out_doc,
                out_page,
                global_dims,
                ref_scale,
                ocg_name="Dimensions",
                on=True,
                parent_ocg=None,
            )

    note_ocg: Optional[int] = None
    if export_dimensions and text_notes:
        if progress_cb:
            progress_cb(len(target_layers), total_steps, "Exporting Text Notes layer...")
        note_ocg = _draw_text_notes_on_pdf(out_doc, out_page, text_notes)

    # Nest child Dim OCG sub-layers inside their parent PDF layers in /OCProperties/D/Order
    if child_dim_ocgs:
        order_tokens: List[str] = []
        for layer, parent_ocg, _ in exported_layer_entries:
            order_tokens.append(f"{parent_ocg} 0 R")
            c_ocg = child_dim_ocgs.get(layer.id)
            if c_ocg is not None:
                order_tokens.append(f"[{c_ocg} 0 R]")
        if global_dim_ocg is not None:
            order_tokens.append(f"{global_dim_ocg} 0 R")
        if note_ocg is not None:
            order_tokens.append(f"{note_ocg} 0 R")
        _set_ocg_order(out_doc, "[" + " ".join(order_tokens) + "]")

    if progress_cb:
        progress_cb(total_steps, total_steps, "Saving layered PDF file...")

    try:
        out_doc.subset_fonts()
    except Exception:
        pass
    out_doc.save(output_path, garbage=3, deflate=True)
    out_doc.close()

    return (exported_count, sheet_w_pt / PT_PER_MM, sheet_h_pt / PT_PER_MM)


def export_overlay_pair_pdf(
    file1_path: str,
    file2_path: str,
    output_path: str,
    layer1_name: str,
    layer2_name: str,
    color1: str = "#e52521",
    color2: str = "#0066ff",
    keep_original_color1: bool = False,
    keep_original_color2: bool = False,
    export_mode: str = "vector_ocg",  # "vector_ocg" or "raster_ocg"
    dpi: int = 300,
    blend_mode: str = "multiply",
    enhance_thin_lines: bool = True,
) -> Tuple[int, int, int]:
    """
    Overlay a pair of PDFs (single-page or multi-page) page-by-page into ONE clean
    multi-page layered OCG PDF with automatic Fit Page-to-Page alignment.
    Uses atomic temp-file replacement so interrupted batch runs never leave corrupt outputs.

    Returns: (pages_exported, page_count_1, page_count_2)
    """
    import os

    doc_mgr = PDFDocumentManager()
    out_doc: Optional[fitz.Document] = None
    tmp_path = output_path + ".tmp"
    try:
        doc1 = doc_mgr.open_document(file1_path)
        doc2 = doc_mgr.open_document(file2_path)
        n1 = len(doc1)
        n2 = len(doc2)
        total_pages = max(n1, n2)
        if total_pages == 0:
            raise ValueError("Both input PDFs have 0 pages.")

        out_dir = os.path.dirname(os.path.abspath(output_path))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        out_doc = fitz.open()
        ocg1_xref = out_doc.add_ocg(layer1_name.strip() or "Layer_1", on=True)
        ocg2_xref = out_doc.add_ocg(layer2_name.strip() or "Layer_2", on=True)

        for p_idx in range(total_pages):
            has1 = p_idx < n1
            has2 = p_idx < n2

            ref_rect = doc1[p_idx].rect if has1 else doc2[p_idx].rect
            sheet_w_pt = max(1.0, float(ref_rect.width))
            sheet_h_pt = max(1.0, float(ref_rect.height))

            out_page = out_doc.new_page(width=sheet_w_pt, height=sheet_h_pt)
            bg = out_page.new_shape()
            bg.draw_rect(fitz.Rect(0, 0, sheet_w_pt, sheet_h_pt))
            bg.finish(color=None, fill=(1.0, 1.0, 1.0))
            bg.commit()

            sides: List[Tuple[int, str, fitz.Document, int, str, bool]] = []
            if has1:
                sides.append((0, file1_path, doc1, ocg1_xref, color1, keep_original_color1))
            if has2:
                sides.append((1, file2_path, doc2, ocg2_xref, color2, keep_original_color2))

            for side_idx, fpath, src_doc, ocg_xref, col_hex, keep_orig in sides:
                src_rect = src_doc[p_idx].rect
                src_w = max(1.0, float(src_rect.width))
                src_h = max(1.0, float(src_rect.height))

                if side_idx == 0 and has1:
                    eff_scale = 1.0
                    dx_pt = 0.0
                    dy_pt = 0.0
                else:
                    eff_scale = min(sheet_w_pt / src_w, sheet_h_pt / src_h)
                    dx_pt = (sheet_w_pt - src_w * eff_scale) * 0.5
                    dy_pt = (sheet_h_pt - src_h * eff_scale) * 0.5

                gs_name = f"GS_P{p_idx}_L{side_idx}"
                _register_extgstate(out_doc, out_page, gs_name, blend_mode, 1.0)

                if export_mode == "vector_ocg":
                    recolor_hex = None if keep_orig else col_hex
                    clean_doc = _prepare_clean_single_page_doc(
                        src_doc, p_idx, recolor_hex=recolor_hex, enhance_thin_lines=enhance_thin_lines
                    )
                    try:
                        before_contents = list(out_page.get_contents())
                        out_page.show_pdf_page(
                            fitz.Rect(0, sheet_h_pt - src_h, src_w, sheet_h_pt),
                            clean_doc,
                            0,
                            oc=ocg_xref,
                            keep_proportion=False,
                            overlay=True,
                        )
                        after_contents = list(out_page.get_contents())
                        new_xrefs = [x for x in after_contents if x not in before_contents]
                        if new_xrefs:
                            c_xref = new_xrefs[-1]
                            raw_stream = out_doc.xref_stream(c_xref).decode("latin1")
                            fm_match = re.search(r"(/\S+)\s+Do", raw_stream)
                            if fm_match:
                                fm_name = fm_match.group(1)
                                # Exact PDF Y-up scale + center offset transform (rotation=0, flip=False)
                                a = eff_scale
                                d = eff_scale
                                e = dx_pt
                                f = sheet_h_pt - dy_pt - eff_scale * src_h
                                new_stream = (
                                    f"q\n"
                                    f"/{gs_name} gs\n"
                                    f"{a:.6f} 0.000000 0.000000 {d:.6f} {e:.6f} {f:.6f} cm\n"
                                    f"{fm_name} Do\n"
                                    f"Q\n"
                                ).encode("latin1")
                                out_doc.update_stream(c_xref, new_stream)
                            else:
                                wrapped = f"q /{gs_name} gs\n{raw_stream}\nQ\n".encode("latin1")
                                out_doc.update_stream(c_xref, wrapped)
                    finally:
                        clean_doc.close()
                else:
                    src_render_dpi = int(round(max(dpi, min(dpi * 1.4, dpi / max(0.35, min(1.0, eff_scale))))))
                    max_dim_pt = max(src_w, src_h)
                    max_allowed_dpi = int((15000 * 72.0) / max(1.0, max_dim_pt))
                    src_render_dpi = max(150, min(src_render_dpi, max_allowed_dpi, 600))

                    rgb = doc_mgr.render_page_rgb_array(fpath, p_idx, dpi=src_render_dpi, use_cache=False)
                    buf = io.BytesIO()
                    if keep_orig:
                        white_rgb = recolor_rgb_on_white(
                            rgb,
                            hex_color=col_hex,
                            opacity_pct=100,
                            enhance_thin_lines=enhance_thin_lines,
                            keep_original_color=True,
                        )
                        src_pil = Image.fromarray(white_rgb, mode="RGB")
                        transformed = transform_image_to_sheet(
                            src_img=src_pil,
                            layer_dpi=src_render_dpi,
                            target_dpi=dpi,
                            sheet_w_pt=sheet_w_pt,
                            sheet_h_pt=sheet_h_pt,
                            eff_scale=eff_scale,
                            rotation_deg=0.0,
                            dx_pt=dx_pt,
                            dy_pt=dy_pt,
                            fillcolor=(255, 255, 255),
                        )
                        if transformed is None:
                            continue
                        pil_img, rect_pt = transformed
                        pil_img.save(buf, format="JPEG", quality=88, optimize=True)
                    else:
                        ink_u8 = rgb_to_ink_gray(
                            rgb,
                            opacity_pct=100,
                            enhance_thin_lines=enhance_thin_lines,
                        )
                        ink_pil = Image.fromarray(ink_u8, mode="L")
                        transformed = transform_image_to_sheet(
                            src_img=ink_pil,
                            layer_dpi=src_render_dpi,
                            target_dpi=dpi,
                            sheet_w_pt=sheet_w_pt,
                            sheet_h_pt=sheet_h_pt,
                            eff_scale=eff_scale,
                            rotation_deg=0.0,
                            dx_pt=dx_pt,
                            dy_pt=dy_pt,
                            fillcolor=0,
                        )
                        if transformed is None:
                            continue
                        ink_sheet_img, rect_pt = transformed
                        p_img = ink_mask_to_indexed_png_image(ink_sheet_img, hex_color=col_hex, levels=16)
                        p_img.save(buf, format="PNG", optimize=True, compress_level=9)

                    img_bytes = buf.getvalue()
                    before_contents = list(out_page.get_contents())
                    out_page.insert_image(
                        fitz.Rect(*rect_pt),
                        stream=img_bytes,
                        oc=ocg_xref,
                        keep_proportion=False,
                        overlay=True,
                    )
                    after_contents = list(out_page.get_contents())
                    new_xrefs = [x for x in after_contents if x not in before_contents]
                    if new_xrefs:
                        c_xref = new_xrefs[-1]
                        raw = out_doc.xref_stream(c_xref)
                        wrapped = f"q /{gs_name} gs\n".encode("latin1") + raw + b"\nQ\n"
                        out_doc.update_stream(c_xref, wrapped)

        try:
            out_doc.subset_fonts()
        except Exception:
            pass
        out_doc.save(tmp_path, garbage=3, deflate=True)
        out_doc.close()
        out_doc = None
        os.replace(tmp_path, output_path)
        return (total_pages, n1, n2)
    finally:
        if out_doc is not None:
            try:
                out_doc.close()
            except Exception:
                pass
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        doc_mgr.close_all()
