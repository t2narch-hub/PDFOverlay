"""AutoCAD R2018 (.DXF) exporter for PDFOverlay.

Features:
  - 1 PDF Layer -> 1 Named AutoCAD BLOCK + 1 Matching AutoCAD LAYER + 1 INSERT in Modelspace
  - True 1:1 metric coordinates in millimeters ($INSUNITS = 4) matching Reference scale
  - Exact overlay transform fidelity (effective_scale, rotation, flip H/V, dX/dY, baked PDF /Rotate)
  - Exact color override preservation:
      * Recolored layers (override): CAD Layer gets exact TrueColor + nearest ACI, Block entities use
        layer '0' + BYBLOCK so the Block immediately displays the exact override color AND can be
        re-colored cleanly in AutoCAD Layer Properties / Properties panel.
      * Original-color layers ('Orig'): preserves each PDF entity's original TrueColor + ACI
        (mapping pure black to ACI 7 for dark Model Space legibility).
  - Respects non-destructive XCLIP boundaries (clips lines & omits geometry/text outside clip polygon)
  - Preserves LWPOLYLINE, CIRCLE, SPLINE, dashed linetypes, lineweights, and editable UTF-8 TrueType MTEXT
  - Optionally exports PDFOverlay Dimensions & Quick Text Notes onto dedicated CAD layers
"""

from __future__ import annotations

from collections import defaultdict
import math
import re
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import ezdxf
from ezdxf import colors as dxf_colors
import pymupdf as fitz

from .models import (
    DimensionItem,
    LayerModel,
    MM_PER_PT,
    TextNoteItem,
    hex_to_rgb_tuple,
)
from .pdf_engine import PDFDocumentManager
from .pdf_exporter import ExportCancelledError

Point2D = Tuple[float, float]
ProgressCallback = Optional[Callable[[int, int, str], None]]
CancelCheck = Optional[Callable[[], bool]]

VALID_DXF_LINEWEIGHTS: Tuple[int, ...] = (
    0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90, 100, 106, 120, 140, 158, 200, 211
)

_ILLEGAL_CAD_CHARS = re.compile(r'[<>/\\\":;?*|=`,\r\n]+')
_DASH_NUM_RE = re.compile(r"[-+]?\d*\.?\d+")
_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")

_ARIAL_ADV_EM: Dict[str, float] = {
    " ": 0.278, "!": 0.278, '"': 0.355, "#": 0.556, "$": 0.556, "%": 0.889,
    "&": 0.667, "'": 0.191, "(": 0.333, ")": 0.333, "*": 0.389, "+": 0.584,
    ",": 0.278, "-": 0.333, ".": 0.278, "/": 0.278,
    "0": 0.556, "1": 0.556, "2": 0.556, "3": 0.556, "4": 0.556,
    "5": 0.556, "6": 0.556, "7": 0.556, "8": 0.556, "9": 0.556,
    ":": 0.278, ";": 0.278, "<": 0.584, "=": 0.584, ">": 0.584, "?": 0.556, "@": 1.015,
    "A": 0.667, "B": 0.667, "C": 0.722, "D": 0.722, "E": 0.667, "F": 0.611,
    "G": 0.778, "H": 0.722, "I": 0.278, "J": 0.500, "K": 0.667, "L": 0.556,
    "M": 0.833, "N": 0.722, "O": 0.778, "P": 0.667, "Q": 0.778, "R": 0.722,
    "S": 0.667, "T": 0.611, "U": 0.722, "V": 0.667, "W": 0.944, "X": 0.667,
    "Y": 0.667, "Z": 0.611,
    "a": 0.556, "b": 0.556, "c": 0.500, "d": 0.556, "e": 0.556, "f": 0.278,
    "g": 0.556, "h": 0.556, "i": 0.222, "j": 0.222, "k": 0.500, "l": 0.222,
    "m": 0.833, "n": 0.556, "o": 0.556, "p": 0.556, "q": 0.556, "r": 0.333,
    "s": 0.500, "t": 0.278, "u": 0.556, "v": 0.500, "w": 0.722, "x": 0.500,
    "y": 0.500, "z": 0.500,
}


def _sanitize_cad_name(name: str, fallback: str = "PDF_LAYER") -> str:
    cleaned = _ILLEGAL_CAD_CHARS.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")[:180]
    return cleaned or fallback


def _unique_cad_name(base: str, used: set[str], fallback: str = "PDF_LAYER") -> str:
    clean = _sanitize_cad_name(base, fallback=fallback)
    cand = clean
    idx = 2
    while cand.lower() in used:
        cand = f"{clean}_{idx}"
        idx += 1
    used.add(cand.lower())
    return cand


def _rgb_to_nearest_aci(r: int, g: int, b: int) -> int:
    best_aci = 7
    best_dist = 1 << 30
    palette = dxf_colors.DXF_DEFAULT_COLORS
    for aci in range(1, min(256, len(palette))):
        packed = palette[aci]
        pr = (packed >> 16) & 0xFF
        pg = (packed >> 8) & 0xFF
        pb = packed & 0xFF
        d = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
        if d < best_dist:
            best_dist = d
            best_aci = aci
    return best_aci


def _hex_to_dxf_color(hex_color: str) -> Tuple[int, int]:
    r, g, b = hex_to_rgb_tuple(hex_color)
    tc = dxf_colors.rgb2int((r, g, b))
    aci = _rgb_to_nearest_aci(r, g, b)
    return aci, tc


def _normalize_pdf_rgb(raw: Any) -> Tuple[float, float, float]:
    if raw is None:
        return (0.0, 0.0, 0.0)
    if isinstance(raw, (int, float)):
        g = max(0.0, min(1.0, float(raw)))
        return (g, g, g)
    seq = list(raw)
    if len(seq) == 1:
        g = max(0.0, min(1.0, float(seq[0])))
        return (g, g, g)
    if len(seq) == 3:
        return (
            max(0.0, min(1.0, float(seq[0]))),
            max(0.0, min(1.0, float(seq[1]))),
            max(0.0, min(1.0, float(seq[2]))),
        )
    if len(seq) >= 4:
        c, m, y, k = float(seq[0]), float(seq[1]), float(seq[2]), float(seq[3])
        return (
            max(0.0, min(1.0, (1.0 - c) * (1.0 - k))),
            max(0.0, min(1.0, (1.0 - m) * (1.0 - k))),
            max(0.0, min(1.0, (1.0 - y) * (1.0 - k))),
        )
    return (0.0, 0.0, 0.0)


def _is_white_rgb_f(rgb_f: Tuple[float, float, float]) -> bool:
    return rgb_f[0] >= 0.96 and rgb_f[1] >= 0.96 and rgb_f[2] >= 0.96


def _resolve_original_dxf_color(rgb_f: Tuple[float, float, float]) -> Tuple[int, Optional[int]]:
    r = max(0, min(255, int(round(rgb_f[0] * 255.0))))
    g = max(0, min(255, int(round(rgb_f[1] * 255.0))))
    b = max(0, min(255, int(round(rgb_f[2] * 255.0))))
    if r < 15 and g < 15 and b < 15:
        return (7, None)  # ACI 7: white on AutoCAD dark Model Space, black when plotted
    if r > 245 and g > 245 and b > 245:
        return (7, None)
    return (_rgb_to_nearest_aci(r, g, b), dxf_colors.rgb2int((r, g, b)))


def _map_lineweight_pt(width_pt: Optional[float]) -> int:
    if width_pt is None or width_pt <= 0:
        return 13
    lw_hundredths = float(width_pt) * MM_PER_PT * 100.0
    return min(VALID_DXF_LINEWEIGHTS, key=lambda v: abs(v - lw_hundredths))


def _parse_dash_pattern(dashes_str: Optional[str]) -> Optional[List[float]]:
    if not dashes_str:
        return None
    s = dashes_str.strip()
    if not s or s.startswith("[]"):
        return None
    bracket_end = s.find("]")
    inside = s[1:bracket_end] if (s.startswith("[") and bracket_end > 0) else s
    nums = [float(x) for x in _DASH_NUM_RE.findall(inside)]
    nums = [x for x in nums if x > 1e-4]
    if not nums:
        return None
    if len(nums) == 1:
        nums = [nums[0], nums[0]]
    return nums


def _ensure_linetype(
    doc: ezdxf.document.Drawing,
    dash_pt: Optional[List[float]],
    pt_to_cad: float,
    ltype_cache: Dict[Tuple[float, ...], str],
) -> str:
    if not dash_pt:
        return "CONTINUOUS"
    scaled = [max(0.5, round(v * pt_to_cad, 2)) for v in dash_pt]
    if len(scaled) % 2 == 1:
        scaled = scaled + scaled
    key = tuple(scaled)
    if key in ltype_cache:
        return ltype_cache[key]
    name = f"PDF_DASH_{len(ltype_cache) + 1}"
    dxf_pattern = [sum(scaled)]
    for idx, val in enumerate(scaled):
        dxf_pattern.append(val if idx % 2 == 0 else -val)
    if name not in doc.linetypes:
        try:
            doc.linetypes.add(name, pattern=dxf_pattern, description="PDF dash pattern")
        except Exception:
            return "DASHED" if "DASHED" in doc.linetypes else "CONTINUOUS"
    ltype_cache[key] = name
    return name


def _ensure_layer(
    doc: ezdxf.document.Drawing,
    layer_name: str,
    aci: int = 7,
    true_color: Optional[int] = None,
    visible: bool = True,
) -> str:
    if layer_name not in doc.layers:
        lyr = doc.layers.add(layer_name, color=aci)
    else:
        lyr = doc.layers.get(layer_name)
        lyr.dxf.color = aci
    if true_color is not None:
        lyr.dxf.true_color = true_color
    if not visible:
        lyr.off()
    return layer_name


def _ensure_ttf_style(doc: ezdxf.document.Drawing, raw_font: Optional[str], flags: int) -> Tuple[str, float]:
    cleaned = _SUBSET_PREFIX_RE.sub("", (raw_font or "").strip()).lower()
    is_bold = bool(flags & 16) or any(k in cleaned for k in ("bold", "heavy", "black", "-bd", "_bd"))
    is_italic = bool(flags & 2) or any(k in cleaned for k in ("italic", "oblique", "-it", "_it"))

    if is_bold and is_italic:
        sname, ttf, fam = "PDFOVL_ARIAL_BI", "arialbi.ttf", "Arial"
    elif is_bold:
        sname, ttf, fam = "PDFOVL_ARIAL_B", "arialbd.ttf", "Arial"
    elif is_italic:
        sname, ttf, fam = "PDFOVL_ARIAL_I", "ariali.ttf", "Arial"
    else:
        sname, ttf, fam = "Standard", "arial.ttf", "Arial"

    if sname not in doc.styles:
        st = doc.styles.add(sname, font=ttf)
    else:
        st = doc.styles.get(sname)
    st.dxf.font = ttf
    st.dxf.width = 1.0
    try:
        st.set_extended_font_data(fam, italic=is_italic, bold=is_bold)
    except Exception:
        pass
    return sname, 0.716


def _escape_mtext(txt: str) -> str:
    out = txt.replace("\u00a0", " ").replace("\t", "    ")
    out = out.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    out = out.replace("\r\n", "\\P").replace("\r", "\\P").replace("\n", "\\P")
    return out


def _char_adv_em(ch: str) -> float:
    adv = _ARIAL_ADV_EM.get(ch)
    if adv is not None:
        return adv
    decomp = unicodedata.normalize("NFD", ch)
    if decomp and decomp[0] in _ARIAL_ADV_EM:
        return _ARIAL_ADV_EM[decomp[0]]
    return 0.556


def _sample_cubic_bezier(p0: Point2D, p1: Point2D, p2: Point2D, p3: Point2D, steps: int = 8) -> List[Point2D]:
    pts: List[Point2D] = []
    for i in range(1, steps + 1):
        t = i / float(steps)
        mt = 1.0 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _try_fit_circle_from_beziers(
    beziers: Sequence[Tuple[Point2D, Point2D, Point2D, Point2D]],
) -> Optional[Tuple[float, float, float]]:
    if len(beziers) != 4:
        return None
    pts: List[Point2D] = []
    for p0, p1, p2, p3 in beziers:
        pts.append(p0)
        pts.extend(_sample_cubic_bezier(p0, p1, p2, p3, steps=4))
    if math.hypot(beziers[0][0][0] - beziers[-1][3][0], beziers[0][0][1] - beziers[-1][3][1]) > 1.0:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    rx = 0.5 * (max(xs) - min(xs))
    ry = 0.5 * (max(ys) - min(ys))
    r = 0.5 * (rx + ry)
    if r < 1e-3 or abs(rx - ry) / r > 0.02:
        return None
    max_err = max(abs(math.hypot(p[0] - cx, p[1] - cy) - r) for p in pts)
    if max_err > max(r * 0.025, 0.2):
        return None
    return (cx, cy, r)


def _join_segments_into_polylines(
    segments: Sequence[Tuple[Point2D, Point2D]],
    tol: float = 0.05,
) -> List[Tuple[List[Point2D], bool]]:
    """Fast spatial-grid polyline joiner to reduce DXF entity count and keep CAD files snappy."""
    if not segments:
        return []
    inv_tol = 1.0 / max(tol, 1e-6)

    def _key(p: Point2D) -> Tuple[int, int]:
        return (int(round(p[0] * inv_tol)), int(round(p[1] * inv_tol)))

    adj: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    seen_edges: set[Tuple[Tuple[int, int], Tuple[int, int]]] = set()
    clean_segs: List[Tuple[Point2D, Point2D]] = []
    for a, b in segments:
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-6:
            continue
        ka, kb = _key(a), _key(b)
        edge_key = (ka, kb) if ka <= kb else (kb, ka)
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)
        idx = len(clean_segs)
        clean_segs.append((a, b))
        adj[ka].append(idx)
        adj[kb].append(idx)

    used = [False] * len(clean_segs)
    chains: List[Tuple[List[Point2D], bool]] = []

    def _find_next(pt: Point2D) -> Optional[Tuple[int, Point2D]]:
        kx, ky = _key(pt)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for s_idx in adj.get((kx + dx, ky + dy), ()):
                    if used[s_idx]:
                        continue
                    sa, sb = clean_segs[s_idx]
                    if math.hypot(sa[0] - pt[0], sa[1] - pt[1]) <= tol:
                        return (s_idx, sb)
                    if math.hypot(sb[0] - pt[0], sb[1] - pt[1]) <= tol:
                        return (s_idx, sa)
        return None

    for i in range(len(clean_segs)):
        if used[i]:
            continue
        used[i] = True
        a, b = clean_segs[i]
        chain = [a, b]

        # Extend forward
        while True:
            nxt = _find_next(chain[-1])
            if nxt is None:
                break
            s_idx, pt = nxt
            used[s_idx] = True
            chain.append(pt)
            if math.hypot(chain[-1][0] - chain[0][0], chain[-1][1] - chain[0][1]) <= tol and len(chain) >= 4:
                break

        # Extend backward
        while True:
            prv = _find_next(chain[0])
            if prv is None:
                break
            s_idx, pt = prv
            used[s_idx] = True
            chain.insert(0, pt)
            if math.hypot(chain[-1][0] - chain[0][0], chain[-1][1] - chain[0][1]) <= tol and len(chain) >= 4:
                break

        is_closed = len(chain) >= 4 and math.hypot(chain[-1][0] - chain[0][0], chain[-1][1] - chain[0][1]) <= tol
        if is_closed:
            chain.pop()
        chains.append((chain, is_closed))

    return chains


def _clip_segment_to_polygon(
    a: Point2D, b: Point2D, layer: LayerModel
) -> Optional[Tuple[Point2D, Point2D]]:
    """Return segment clipped against layer.clip_polygon (if XCLIP is active)."""
    if not layer.has_clip():
        return (a, b)
    a_in = layer.point_in_clip_local(a[0], a[1], margin=0.25)
    b_in = layer.point_in_clip_local(b[0], b[1], margin=0.25)
    if a_in and b_in:
        return (a, b)

    poly = layer.clip_polygon
    n = len(poly)
    ts: List[float] = []
    if a_in:
        ts.append(0.0)
    if b_in:
        ts.append(1.0)

    dx, dy = b[0] - a[0], b[1] - a[1]
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        ex, ey = x2 - x1, y2 - y1
        denom = dx * ey - dy * ex
        if abs(denom) < 1e-12:
            continue
        t = ((x1 - a[0]) * ey - (y1 - a[1]) * ex) / denom
        u = ((x1 - a[0]) * dy - (y1 - a[1]) * dx) / denom
        if -1e-6 <= t <= 1.0 + 1e-6 and -1e-6 <= u <= 1.0 + 1e-6:
            ts.append(max(0.0, min(1.0, t)))

    if len(ts) < 2:
        return None
    ts.sort()
    # Find longest sub-interval whose midpoint lies inside clip_polygon
    best_pair: Optional[Tuple[float, float]] = None
    best_len = 0.0
    for i in range(len(ts) - 1):
        t0, t1 = ts[i], ts[i + 1]
        if t1 - t0 <= 1e-5:
            continue
        tm = 0.5 * (t0 + t1)
        mx, my = a[0] + dx * tm, a[1] + dy * tm
        if layer.point_in_clip_local(mx, my, margin=0.25):
            if (t1 - t0) > best_len:
                best_len = t1 - t0
                best_pair = (t0, t1)
    if best_pair is None:
        return None
    t0, t1 = best_pair
    return ((a[0] + dx * t0, a[1] + dy * t0), (a[0] + dx * t1, a[1] + dy * t1))


def _prepare_upright_page_doc(src_doc: fitz.Document, page_num: int) -> fitz.Document:
    """Create a 1-page in-memory PDF with /Rotate baked upright and origin shifted to (0, 0)."""
    tmp = fitz.open()
    tmp.insert_pdf(src_doc, from_page=page_num, to_page=page_num)
    page = tmp[0]
    if int(page.rotation) % 360 != 0:
        try:
            page.remove_rotation()
        except Exception:
            pass
    rect = page.rect
    if abs(rect.x0) > 1e-3 or abs(rect.y0) > 1e-3:
        norm = fitz.open()
        np = norm.new_page(width=rect.width, height=rect.height)
        np.show_pdf_page(fitz.Rect(0.0, 0.0, rect.width, rect.height), tmp, 0)
        tmp.close()
        return norm
    return tmp


def export_overlay_dxf(
    output_path: str,
    layers: List[LayerModel],
    doc_manager: PDFDocumentManager,
    dimensions: Optional[List[DimensionItem]] = None,
    text_notes: Optional[List[TextNoteItem]] = None,
    include_hidden_layers: bool = False,
    export_dimensions: bool = True,
    progress_cb: ProgressCallback = None,
    cancel_check: CancelCheck = None,
) -> Dict[str, Any]:
    """Export all overlay PDF layers to a 1:1 AutoCAD R2018 DXF where 1 Layer = 1 Block + Override Colors.

    Returns summary dict: {"blocks": int, "entities": int, "dims": int, "notes": int}.
    """
    if not layers:
        raise ValueError("No PDF layers loaded to export.")

    ref = next((l for l in layers if l.is_reference), layers[0])
    ref_scale = max(1e-6, float(ref.drawing_scale))
    sheet_h_pt = float(ref.page_height_pt)
    pt_to_mm_1to1 = MM_PER_PT * ref_scale

    export_layers = [l for l in layers if include_hidden_layers or l.visible]
    if not export_layers:
        raise ValueError("No visible PDF layers to export.")

    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4  # Millimeters
    doc.header["$MEASUREMENT"] = 1  # Metric
    msp = doc.modelspace()

    used_names: set[str] = {"0", "defpoints"}
    ltype_cache: Dict[Tuple[float, ...], str] = {}
    total_blocks = 0
    total_entities = 0
    total_steps = len(export_layers) + (1 if export_dimensions else 0) + 1

    def sheet_to_cad(sx: float, sy: float) -> Point2D:
        return (sx * pt_to_mm_1to1, (sheet_h_pt - sy) * pt_to_mm_1to1)

    for idx_l, layer in enumerate(export_layers):
        if cancel_check and cancel_check():
            raise ExportCancelledError()
        if progress_cb:
            progress_cb(
                idx_l,
                total_steps,
                f"Converting Layer {idx_l + 1}/{len(export_layers)} to AutoCAD Block: {layer.layer_name}",
            )

        cad_name = _unique_cad_name(layer.layer_name, used_names, fallback=f"PDF_LAYER_{idx_l + 1}")
        override_color = not bool(layer.keep_original_color)

        if override_color:
            lyr_aci, lyr_tc = _hex_to_dxf_color(layer.color)
            _ensure_layer(doc, cad_name, aci=lyr_aci, true_color=lyr_tc, visible=layer.visible)
        else:
            lyr_aci, lyr_tc = 7, None
            _ensure_layer(doc, cad_name, aci=7, true_color=None, visible=layer.visible)

        blk = doc.blocks.new(name=cad_name)

        # Compute block anchor (bottom-left of transformed layer bbox in CAD 1:1 mm)
        sb = layer.sheet_bbox(ref_scale)
        c_bl = sheet_to_cad(sb[0], sb[3])
        bx0, by0 = float(c_bl[0]), float(c_bl[1])

        def local_to_blk(px: float, py: float) -> Point2D:
            sx, sy = layer.local_to_sheet(px, py, ref_scale)
            cx, cy = sheet_to_cad(sx, sy)
            return (cx - bx0, cy - by0)

        # Effective linear scale factor from layer local pt -> CAD mm (for text heights & dashes)
        eff_scale = layer.effective_scale(ref_scale)
        local_pt_to_cad = eff_scale * pt_to_mm_1to1

        src_doc = doc_manager.open_document(layer.file_path)
        tmp_doc = _prepare_upright_page_doc(src_doc, layer.page_num)
        try:
            page = tmp_doc[0]
            page_area_pt2 = max(float(page.rect.width) * float(page.rect.height), 1.0)
            drawings = page.get_drawings()

            # StyleKey -> straight segments bucket for clean LWPOLYLINE joining
            StyleKey = Tuple[int, Optional[int], str, int]
            seg_buckets: Dict[StyleKey, List[Tuple[Point2D, Point2D]]] = defaultdict(list)

            for idx_d, d in enumerate(drawings):
                if (idx_d & 511) == 0 and cancel_check and cancel_check():
                    raise ExportCancelledError()

                stroke_raw = d.get("color")
                fill_raw = d.get("fill")
                items = d.get("items", [])

                # 1. Small solid fills (e.g. dim arrowheads, column poches) — skip huge white sheet backgrounds
                if fill_raw is not None:
                    fill_rgb = _normalize_pdf_rgb(fill_raw)
                    if not _is_white_rgb_f(fill_rgb):
                        rect_d = d.get("rect")
                        area_ok = True
                        if rect_d is not None:
                            d_area = abs((rect_d.x1 - rect_d.x0) * (rect_d.y1 - rect_d.y0))
                            if d_area >= page_area_pt2 * 0.85:
                                area_ok = False
                        if area_ok:
                            fill_poly: List[Point2D] = []
                            for it in items:
                                op = it[0]
                                if op == "l":
                                    if not fill_poly:
                                        fill_poly.append((float(it[1].x), float(it[1].y)))
                                    fill_poly.append((float(it[2].x), float(it[2].y)))
                                elif op == "re":
                                    r = it[1]
                                    fill_poly = [
                                        (r.x0, r.y0),
                                        (r.x1, r.y0),
                                        (r.x1, r.y1),
                                        (r.x0, r.y1),
                                    ]
                                elif op == "qu":
                                    q = it[1]
                                    fill_poly = [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)]
                            if len(fill_poly) >= 3:
                                cx_loc = sum(p[0] for p in fill_poly) / len(fill_poly)
                                cy_loc = sum(p[1] for p in fill_poly) / len(fill_poly)
                                if layer.point_in_clip_local(cx_loc, cy_loc, margin=0.5):
                                    if override_color:
                                        h_attribs: Dict[str, Any] = {"layer": "0", "color": 0}
                                        h_aci, h_tc = 0, None
                                    else:
                                        h_aci, h_tc = _resolve_original_dxf_color(fill_rgb)
                                        h_attribs = {"layer": "0", "color": h_aci}
                                        if h_tc is not None:
                                            h_attribs["true_color"] = h_tc
                                    try:
                                        hatch = blk.add_hatch(dxfattribs=h_attribs)
                                        hatch.set_solid_fill(color=h_aci)
                                        if h_tc is not None:
                                            hatch.rgb = (
                                                int(round(fill_rgb[0] * 255)),
                                                int(round(fill_rgb[1] * 255)),
                                                int(round(fill_rgb[2] * 255)),
                                            )
                                        blk_pts = [local_to_blk(px, py) for px, py in fill_poly]
                                        hatch.paths.add_polyline_path(blk_pts, is_closed=True)
                                        total_entities += 1
                                    except Exception:
                                        pass

                # 2. Vector Strokes (lines, rects, quads, circles, cubic Beziers)
                if stroke_raw is None:
                    continue
                stroke_rgb = _normalize_pdf_rgb(stroke_raw)
                if _is_white_rgb_f(stroke_rgb):
                    continue

                if override_color:
                    s_aci, s_tc = 0, None  # BYBLOCK -> inherits CAD Layer / Insert TrueColor override!
                else:
                    s_aci, s_tc = _resolve_original_dxf_color(stroke_rgb)

                lw = _map_lineweight_pt(d.get("width"))
                dash_pt = _parse_dash_pattern(d.get("dashes"))
                ltype = _ensure_linetype(doc, dash_pt, local_pt_to_cad, ltype_cache)

                base_attribs: Dict[str, Any] = {
                    "layer": "0",
                    "color": s_aci,
                    "linetype": ltype,
                    "lineweight": lw,
                }
                if s_tc is not None:
                    base_attribs["true_color"] = s_tc

                style_key: StyleKey = (s_aci, s_tc, ltype, lw)
                bezier_run: List[Tuple[Point2D, Point2D, Point2D, Point2D]] = []

                def flush_beziers() -> None:
                    nonlocal total_entities
                    if not bezier_run:
                        return
                    circle = _try_fit_circle_from_beziers(bezier_run)
                    if circle is not None:
                        cx, cy, rad = circle
                        blk.add_circle((cx, cy), radius=rad, dxfattribs=dict(base_attribs))
                        total_entities += 1
                    else:
                        for p0, p1, p2, p3 in bezier_run:
                            try:
                                blk.add_open_spline(
                                    control_points=[p0, p1, p2, p3],
                                    degree=3,
                                    dxfattribs=dict(base_attribs),
                                )
                                total_entities += 1
                            except Exception:
                                sampled = [p0] + _sample_cubic_bezier(p0, p1, p2, p3, steps=8)
                                blk.add_lwpolyline(sampled, dxfattribs=dict(base_attribs))
                                total_entities += 1
                    bezier_run.clear()

                for item in items:
                    op = item[0]
                    if op == "c":
                        lp0 = (float(item[1].x), float(item[1].y))
                        lp3 = (float(item[4].x), float(item[4].y))
                        if layer.has_clip() and not (
                            layer.point_in_clip_local(*lp0, margin=0.5)
                            or layer.point_in_clip_local(*lp3, margin=0.5)
                        ):
                            flush_beziers()
                            continue
                        bezier_run.append(
                            (
                                local_to_blk(*lp0),
                                local_to_blk(float(item[2].x), float(item[2].y)),
                                local_to_blk(float(item[3].x), float(item[3].y)),
                                local_to_blk(*lp3),
                            )
                        )
                        continue

                    flush_beziers()

                    if op == "l":
                        la = (float(item[1].x), float(item[1].y))
                        lb = (float(item[2].x), float(item[2].y))
                        clipped = _clip_segment_to_polygon(la, lb, layer)
                        if clipped is not None:
                            seg_buckets[style_key].append(
                                (local_to_blk(*clipped[0]), local_to_blk(*clipped[1]))
                            )
                    elif op == "re":
                        r = item[1]
                        corners = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
                        if layer.has_clip():
                            for ci in range(4):
                                clipped = _clip_segment_to_polygon(corners[ci], corners[(ci + 1) % 4], layer)
                                if clipped is not None:
                                    seg_buckets[style_key].append(
                                        (local_to_blk(*clipped[0]), local_to_blk(*clipped[1]))
                                    )
                        else:
                            pts = [local_to_blk(cx, cy) for cx, cy in corners]
                            blk.add_lwpolyline(pts, close=True, dxfattribs=dict(base_attribs))
                            total_entities += 1
                    elif op == "qu":
                        q = item[1]
                        corners = [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)]
                        if layer.has_clip():
                            for ci in range(4):
                                clipped = _clip_segment_to_polygon(corners[ci], corners[(ci + 1) % 4], layer)
                                if clipped is not None:
                                    seg_buckets[style_key].append(
                                        (local_to_blk(*clipped[0]), local_to_blk(*clipped[1]))
                                    )
                        else:
                            pts = [local_to_blk(cx, cy) for cx, cy in corners]
                            blk.add_lwpolyline(pts, close=True, dxfattribs=dict(base_attribs))
                            total_entities += 1

                flush_beziers()

            # Join connected straight segments into clean LWPOLYLINEs inside this Block
            join_tol = max(0.05 * local_pt_to_cad, 1e-4)
            for (s_aci, s_tc, ltype, lw), segs in seg_buckets.items():
                attribs: Dict[str, Any] = {
                    "layer": "0",
                    "color": s_aci,
                    "linetype": ltype,
                    "lineweight": lw,
                }
                if s_tc is not None:
                    attribs["true_color"] = s_tc
                for pts, is_closed in _join_segments_into_polylines(segs, tol=join_tol):
                    if len(pts) == 2 and not is_closed:
                        blk.add_line(pts[0], pts[1], dxfattribs=dict(attribs))
                    else:
                        blk.add_lwpolyline(pts, close=is_closed, dxfattribs=dict(attribs))
                    total_entities += 1

            # 3. Export editable TrueType PDF text as UTF-8 MTEXT inside this Block
            text_dict = page.get_text("dict")
            for tblock in text_dict.get("blocks", []):
                if tblock.get("type") != 0:
                    continue
                for line in tblock.get("lines", []):
                    ldx, ldy = line.get("dir", (1.0, 0.0))
                    for span in line.get("spans", []):
                        txt = span.get("text", "")
                        if not txt or not txt.strip():
                            continue
                        bbox = span.get("bbox")
                        origin = span.get("origin")
                        if not origin:
                            b = bbox or (0.0, 0.0, 0.0, 0.0)
                            origin = (b[0], b[3])
                        ox_loc, oy_loc = float(origin[0]), float(origin[1])
                        if layer.has_clip() and not layer.point_in_clip_local(ox_loc, oy_loc, margin=1.0):
                            continue

                        p_ori = local_to_blk(ox_loc, oy_loc)
                        p_dir = local_to_blk(ox_loc + float(ldx) * 10.0, oy_loc + float(ldy) * 10.0)
                        angle_deg = math.degrees(math.atan2(p_dir[1] - p_ori[1], p_dir[0] - p_ori[0]))

                        size_pt = max(float(span.get("size", 8.0)), 1.0)
                        style_name, cap_ratio = _ensure_ttf_style(
                            doc, span.get("font"), int(span.get("flags", 0))
                        )
                        char_h = max(0.5, size_pt * local_pt_to_cad * cap_ratio)

                        # Calibrate horizontal width factor against span bbox to prevent table collisions
                        escaped = _escape_mtext(txt)
                        wf = 1.0
                        if bbox and len(bbox) >= 4:
                            bw = max(float(bbox[2]) - float(bbox[0]), 0.0)
                            bh = max(float(bbox[3]) - float(bbox[1]), 0.0)
                            norm = math.hypot(ldx, ldy) or 1.0
                            ux, uy = abs(ldx) / norm, abs(ldy) / norm
                            actual_pt = bw if ux >= 0.96 else (bh if uy >= 0.96 else 0.0)
                            est_pt = sum(_char_adv_em(ch) for ch in txt) * size_pt
                            if actual_pt > 0.5 and est_pt > 0.5 and len(txt.strip()) > 2:
                                wf = max(0.55, min(1.10, actual_pt / est_pt))
                        payload = f"{{\\W{wf:.2f};{escaped}}}" if abs(wf - 1.0) >= 0.03 else escaped

                        if override_color:
                            t_aci, t_tc = 0, None
                        else:
                            cint = int(span.get("color", 0))
                            tr = ((cint >> 16) & 0xFF) / 255.0
                            tg = ((cint >> 8) & 0xFF) / 255.0
                            tb = (cint & 0xFF) / 255.0
                            t_aci, t_tc = _resolve_original_dxf_color((tr, tg, tb))

                        t_attribs: Dict[str, Any] = {
                            "layer": "0",
                            "color": t_aci,
                            "style": style_name,
                            "char_height": char_h,
                            "rotation": angle_deg,
                            "attachment_point": 7,
                        }
                        if t_tc is not None:
                            t_attribs["true_color"] = t_tc
                        try:
                            mt = blk.add_mtext(payload, dxfattribs=t_attribs)
                            mt.set_location(p_ori, rotation=angle_deg, attachment_point=7)
                            total_entities += 1
                        except Exception:
                            pass
        finally:
            tmp_doc.close()

        # Insert the Block Reference onto its matching AutoCAD Layer (color BYLAYER -> inherits exact TrueColor override!)
        ins_attribs: Dict[str, Any] = {"layer": cad_name, "color": 256}
        msp.add_blockref(cad_name, insert=(bx0, by0), dxfattribs=ins_attribs)
        total_blocks += 1

    # 4. Export PDFOverlay Dimensions & Quick Text Notes (if enabled)
    dims_exported = 0
    notes_exported = 0
    if export_dimensions:
        if progress_cb:
            progress_cb(len(export_layers), total_steps, "Exporting Dimensions & Text Notes to DXF...")
        by_id = {l.id: l for l in layers}
        if dimensions:
            for dim in dimensions:
                owner_id = dim.owner_layer_id()
                owner = by_id.get(owner_id) if owner_id else None
                if owner is not None and not include_hidden_layers and not (owner.visible and owner.dim_visible):
                    continue
                dim.sync_from_layers(by_id, ref_scale)
                d_layer_raw = f"DIM_{owner.layer_name}" if owner is not None else "OVERLAY_DIMENSIONS"
                d_layer = _sanitize_cad_name(d_layer_raw, fallback="OVERLAY_DIMENSIONS")
                d_aci, d_tc = _hex_to_dxf_color(dim.color)
                _ensure_layer(doc, d_layer, aci=d_aci, true_color=d_tc, visible=True)

                d_attribs: Dict[str, Any] = {
                    "layer": d_layer,
                    "color": d_aci,
                    "true_color": d_tc,
                    "lineweight": _map_lineweight_pt(dim.line_width),
                }
                cad_pts = [sheet_to_cad(px, py) for px, py in dim.points]
                label_text = dim.format_value(ref_scale)
                text_h = max(1.5, float(dim.font_size) * pt_to_mm_1to1 * 0.85)
                style_name, _ = _ensure_ttf_style(doc, "Arial", 16)

                if dim.kind == "distance" and len(cad_pts) >= 2:
                    p1, p2 = cad_pts[0], cad_pts[1]
                    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                    seg_len = math.hypot(dx, dy)
                    if seg_len > 1e-4:
                        ux, uy = dx / seg_len, dy / seg_len
                        # Note sheet Y is inverted vs CAD Y -> flip normal sign cleanly
                        nx, ny = uy, -ux
                        off_cad = float(dim.offset_pt) * pt_to_mm_1to1
                        d1 = (p1[0] + nx * off_cad, p1[1] + ny * off_cad)
                        d2 = (p2[0] + nx * off_cad, p2[1] + ny * off_cad)
                        msp.add_line(d1, d2, dxfattribs=dict(d_attribs))
                        if abs(off_cad) > 1e-3:
                            msp.add_line(p1, d1, dxfattribs=dict(d_attribs))
                            msp.add_line(p2, d2, dxfattribs=dict(d_attribs))
                        # Architectural 45° ticks at endpoints
                        tick_r = max(text_h * 0.45, 2.0)
                        for tp in (d1, d2):
                            tx = (ux + nx) * 0.7071 * tick_r
                            ty = (uy + ny) * 0.7071 * tick_r
                            msp.add_line(
                                (tp[0] - tx, tp[1] - ty),
                                (tp[0] + tx, tp[1] + ty),
                                dxfattribs=dict(d_attribs),
                            )
                        ang = math.degrees(math.atan2(dy, dx))
                        if ang > 90.0 or ang <= -90.0:
                            ang = (ang + 180.0) % 360.0
                        mid = ((d1[0] + d2[0]) * 0.5, (d1[1] + d2[1]) * 0.5)
                        mt = msp.add_mtext(
                            _escape_mtext(label_text),
                            dxfattribs={
                                "layer": d_layer,
                                "color": d_aci,
                                "true_color": d_tc,
                                "style": style_name,
                                "char_height": text_h,
                                "rotation": ang,
                                "attachment_point": 8,  # Bottom-Center
                            },
                        )
                        mt.set_location(mid, rotation=ang, attachment_point=8)
                        dims_exported += 1
                elif len(cad_pts) >= 2:
                    is_area = dim.kind == "area"
                    msp.add_lwpolyline(cad_pts, close=is_area, dxfattribs=dict(d_attribs))
                    cx = sum(p[0] for p in cad_pts) / len(cad_pts)
                    cy = sum(p[1] for p in cad_pts) / len(cad_pts)
                    mt = msp.add_mtext(
                        _escape_mtext(label_text),
                        dxfattribs={
                            "layer": d_layer,
                            "color": d_aci,
                            "true_color": d_tc,
                            "style": style_name,
                            "char_height": text_h,
                            "attachment_point": 5,  # Middle-Center
                        },
                    )
                    mt.set_location((cx, cy), attachment_point=5)
                    dims_exported += 1

        if text_notes:
            n_layer = _sanitize_cad_name("OVERLAY_NOTES")
            _ensure_layer(doc, n_layer, aci=1, true_color=None, visible=True)
            for note in text_notes:
                if not note.text.strip():
                    continue
                n_aci, n_tc = _hex_to_dxf_color(note.text_color)
                flags = (16 if note.bold else 0) | (2 if note.italic else 0)
                style_name, _ = _ensure_ttf_style(doc, note.font_family, flags)
                pos = sheet_to_cad(note.x_pt, note.y_pt)
                ch = max(2.0, float(note.font_size) * pt_to_mm_1to1 * 0.85)
                mt = msp.add_mtext(
                    _escape_mtext(note.text),
                    dxfattribs={
                        "layer": n_layer,
                        "color": n_aci,
                        "true_color": n_tc,
                        "style": style_name,
                        "char_height": ch,
                        "attachment_point": 1,  # Top-Left
                    },
                )
                mt.set_location(pos, attachment_point=1)
                notes_exported += 1

    if progress_cb:
        progress_cb(total_steps - 1, total_steps, "Writing AutoCAD R2018 .DXF file...")

    doc.saveas(output_path)

    if progress_cb:
        progress_cb(total_steps, total_steps, "Done!")

    return {
        "blocks": total_blocks,
        "entities": total_entities,
        "dims": dims_exported,
        "notes": notes_exported,
    }
