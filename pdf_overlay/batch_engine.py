from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import os
from typing import Any, Dict, List, Optional, Tuple

from .pdf_exporter import export_overlay_pair_pdf


@dataclass
class BatchConfig:
    mode: str = "single_folder"  # "single_folder" or "two_folders"
    input_dir_1: str = ""
    input_dir_2: str = ""
    suffix_a: str = "_A"
    suffix_b: str = "_B"
    output_dir: str = ""
    recursive: bool = True
    overwrite: bool = False
    swapped: bool = False  # False: A/Dir1=Layer1(REF), B/Dir2=Layer2; True: reversed
    color1: str = "#e52521"  # Default Red
    color2: str = "#0066ff"  # Default Blue
    keep_original_color1: bool = False
    keep_original_color2: bool = False
    ocg1_override: str = ""  # Empty = smart auto name
    ocg2_override: str = ""
    export_mode: str = "vector_ocg"  # "vector_ocg" or "raster_ocg"
    dpi: int = 300
    blend_mode: str = "multiply"
    enhance_thin_lines: bool = True


@dataclass
class BatchPair:
    rel_dir: str
    base_name: str
    file1_path: str
    file2_path: str
    layer1_name: str
    layer2_name: str
    output_path: str
    output_exists: bool = False


@dataclass
class BatchUnmatched:
    rel_path: str
    full_path: str
    side: str
    reason: str


@dataclass
class BatchScanResult:
    pairs: List[BatchPair] = field(default_factory=list)
    unmatched: List[BatchUnmatched] = field(default_factory=list)


@dataclass
class BatchJobResult:
    base_name: str
    rel_output: str
    output_path: str
    status: str  # "ok", "skipped", "error"
    pages: int = 0
    pages_1: int = 0
    pages_2: int = 0
    warning: str = ""
    error: str = ""


def recommended_worker_count(total_jobs: int) -> int:
    """Pick safe multi-core worker count (4-6 max) leaving headroom so UI stays responsive."""
    cpus = os.cpu_count() or 2
    if cpus >= 8:
        target = min(6, cpus - 2)
    elif cpus >= 4:
        target = min(4, cpus - 1)
    else:
        target = 1
    return max(1, min(target, max(1, int(total_jobs))))


def _is_subpath(path: str, parent: str) -> bool:
    if not parent:
        return False
    try:
        p_abs = os.path.normcase(os.path.abspath(path))
        par_abs = os.path.normcase(os.path.abspath(parent))
        return p_abs == par_abs or p_abs.startswith(par_abs + os.sep)
    except Exception:
        return False


def _collect_pdfs(root_dir: str, recursive: bool, exclude_dir: str = "") -> List[Tuple[str, str]]:
    """Return sorted list of (rel_path, abs_path) for all .pdf files under root_dir."""
    if not root_dir or not os.path.isdir(root_dir):
        return []
    root_abs = os.path.abspath(root_dir)
    results: List[Tuple[str, str]] = []
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root_abs):
            # Prune output_dir if user placed output inside input folder
            if exclude_dir:
                dirnames[:] = [
                    d for d in dirnames if not _is_subpath(os.path.join(dirpath, d), exclude_dir)
                ]
            dirnames.sort(key=lambda s: s.lower())
            for fn in sorted(filenames, key=lambda s: s.lower()):
                if not fn.lower().endswith(".pdf"):
                    continue
                full = os.path.join(dirpath, fn)
                if exclude_dir and _is_subpath(full, exclude_dir):
                    continue
                rel = os.path.relpath(full, root_abs)
                results.append((rel, full))
    else:
        for fn in sorted(os.listdir(root_abs), key=lambda s: s.lower()):
            if not fn.lower().endswith(".pdf"):
                continue
            full = os.path.join(root_abs, fn)
            if os.path.isfile(full):
                results.append((fn, full))
    return results


def _resolve_output_path(output_dir: str, rel_dir: str, base_stem: str) -> str:
    fname = f"{base_stem}_overlay.pdf"
    if not output_dir:
        return os.path.join(rel_dir, fname) if rel_dir and rel_dir != "." else fname
    if rel_dir and rel_dir != ".":
        return os.path.join(output_dir, rel_dir, fname)
    return os.path.join(output_dir, fname)


def scan_batch_pairs(config: BatchConfig) -> BatchScanResult:
    """
    Scan input folder(s) and pair PDFs according to config.mode:
    - "single_folder": split files by case-insensitive suffix_a and suffix_b (skipping *_overlay.pdf)
    - "two_folders": match files by identical relative path (or filename if non-recursive)
    """
    scan = BatchScanResult()
    out_dir = os.path.abspath(config.output_dir) if config.output_dir else ""

    if config.mode == "single_folder":
        suf_a = (config.suffix_a or "_A").strip()
        suf_b = (config.suffix_b or "_B").strip()
        if not suf_a or not suf_b or suf_a.lower() == suf_b.lower():
            return scan

        pdfs = _collect_pdfs(config.input_dir_1, config.recursive, exclude_dir=out_dir)
        # Key: (norm_rel_dir, lower_base_stem) -> {"rel_dir": str, "base": str, "A": (rel, full), "B": (rel, full)}
        groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
        order_keys: List[Tuple[str, str]] = []

        suf_a_low = suf_a.lower()
        suf_b_low = suf_b.lower()
        # Check longer suffix first in case one suffix is a prefix/suffix of the other
        check_a_first = len(suf_a_low) >= len(suf_b_low)

        for rel, full in pdfs:
            rel_dir = os.path.dirname(rel)
            stem = os.path.splitext(os.path.basename(rel))[0]
            stem_low = stem.lower()
            if stem_low.endswith("_overlay"):
                continue

            matched_side: Optional[str] = None
            base_stem = ""
            checks = [("A", suf_a_low), ("B", suf_b_low)] if check_a_first else [("B", suf_b_low), ("A", suf_a_low)]
            for side, suf_low in checks:
                if stem_low.endswith(suf_low) and len(stem) > len(suf_low):
                    matched_side = side
                    base_stem = stem[: len(stem) - len(suf_low)]
                    break

            if matched_side is None:
                scan.unmatched.append(
                    BatchUnmatched(
                        rel_path=rel,
                        full_path=full,
                        side="Other",
                        reason=f"Filename does not end with '{suf_a}' or '{suf_b}'",
                    )
                )
                continue

            key = (os.path.normcase(rel_dir), base_stem.lower())
            if key not in groups:
                groups[key] = {"rel_dir": rel_dir, "base": base_stem, "A": None, "B": None}
                order_keys.append(key)
            if groups[key][matched_side] is None:
                groups[key][matched_side] = (rel, full)
            else:
                scan.unmatched.append(
                    BatchUnmatched(
                        rel_path=rel,
                        full_path=full,
                        side=f"Side {matched_side}",
                        reason=f"Duplicate match for '{base_stem}' ({matched_side})",
                    )
                )

        for key in order_keys:
            g = groups[key]
            item_a = g["A"]
            item_b = g["B"]
            if item_a is not None and item_b is not None:
                first_rel, first_full = (item_b if config.swapped else item_a)
                second_rel, second_full = (item_a if config.swapped else item_b)
                l1_name = config.ocg1_override.strip() or os.path.splitext(os.path.basename(first_rel))[0]
                l2_name = config.ocg2_override.strip() or os.path.splitext(os.path.basename(second_rel))[0]
                if l1_name == l2_name:
                    l1_name = f"{l1_name} (1)"
                    l2_name = f"{l2_name} (2)"
                out_path = _resolve_output_path(out_dir, g["rel_dir"], g["base"])
                scan.pairs.append(
                    BatchPair(
                        rel_dir=g["rel_dir"],
                        base_name=g["base"],
                        file1_path=first_full,
                        file2_path=second_full,
                        layer1_name=l1_name,
                        layer2_name=l2_name,
                        output_path=out_path,
                        output_exists=bool(out_dir and os.path.exists(out_path)),
                    )
                )
            elif item_a is not None:
                scan.unmatched.append(
                    BatchUnmatched(
                        rel_path=item_a[0],
                        full_path=item_a[1],
                        side=f"Only '{suf_a}'",
                        reason=f"Missing matching '{suf_b}' file",
                    )
                )
            elif item_b is not None:
                scan.unmatched.append(
                    BatchUnmatched(
                        rel_path=item_b[0],
                        full_path=item_b[1],
                        side=f"Only '{suf_b}'",
                        reason=f"Missing matching '{suf_a}' file",
                    )
                )
        return scan

    # Mode 2: Two separate folders matched by identical relative path / filename
    pdfs_1 = _collect_pdfs(config.input_dir_1, config.recursive, exclude_dir=out_dir)
    pdfs_2 = _collect_pdfs(config.input_dir_2, config.recursive, exclude_dir=out_dir)

    map_1: Dict[str, Tuple[str, str]] = {os.path.normcase(rel): (rel, full) for rel, full in pdfs_1}
    map_2: Dict[str, Tuple[str, str]] = {os.path.normcase(rel): (rel, full) for rel, full in pdfs_2}

    dir1_label = os.path.basename(os.path.normpath(config.input_dir_1)) if config.input_dir_1 else "Folder_1"
    dir2_label = os.path.basename(os.path.normpath(config.input_dir_2)) if config.input_dir_2 else "Folder_2"
    if dir1_label == dir2_label:
        dir1_label = f"{dir1_label}_1"
        dir2_label = f"{dir2_label}_2"

    all_keys = sorted(set(map_1.keys()) | set(map_2.keys()))
    for k in all_keys:
        it1 = map_1.get(k)
        it2 = map_2.get(k)
        if it1 is not None and it2 is not None:
            rel1, full1 = it1
            _rel2, full2 = it2
            first_full, second_full = (full2, full1) if config.swapped else (full1, full2)
            def_l1, def_l2 = (dir2_label, dir1_label) if config.swapped else (dir1_label, dir2_label)
            l1_name = config.ocg1_override.strip() or def_l1
            l2_name = config.ocg2_override.strip() or def_l2
            if l1_name == l2_name:
                l1_name = f"{l1_name} (1)"
                l2_name = f"{l2_name} (2)"
            rel_dir = os.path.dirname(rel1)
            base_stem = os.path.splitext(os.path.basename(rel1))[0]
            out_path = _resolve_output_path(out_dir, rel_dir, base_stem)
            scan.pairs.append(
                BatchPair(
                    rel_dir=rel_dir,
                    base_name=base_stem,
                    file1_path=first_full,
                    file2_path=second_full,
                    layer1_name=l1_name,
                    layer2_name=l2_name,
                    output_path=out_path,
                    output_exists=bool(out_dir and os.path.exists(out_path)),
                )
            )
        elif it1 is not None:
            scan.unmatched.append(
                BatchUnmatched(
                    rel_path=it1[0],
                    full_path=it1[1],
                    side=f"Only in {dir1_label}",
                    reason=f"No matching file in '{dir2_label}'",
                )
            )
        elif it2 is not None:
            scan.unmatched.append(
                BatchUnmatched(
                    rel_path=it2[0],
                    full_path=it2[1],
                    side=f"Only in {dir2_label}",
                    reason=f"No matching file in '{dir1_label}'",
                )
            )
    return scan


def run_single_pair_job(payload: Dict[str, Any]) -> BatchJobResult:
    """
    Picklable top-level worker task executed in ProcessPoolExecutor processes.
    Opens and closes documents per pair so memory usage stays flat across 1,000+ pairs.
    """
    base_name = str(payload["base_name"])
    rel_output = str(payload["rel_output"])
    output_path = str(payload["output_path"])
    overwrite = bool(payload["overwrite"])

    if not overwrite and os.path.exists(output_path):
        return BatchJobResult(
            base_name=base_name,
            rel_output=rel_output,
            output_path=output_path,
            status="skipped",
        )

    try:
        pages, n1, n2 = export_overlay_pair_pdf(
            file1_path=str(payload["file1_path"]),
            file2_path=str(payload["file2_path"]),
            output_path=output_path,
            layer1_name=str(payload["layer1_name"]),
            layer2_name=str(payload["layer2_name"]),
            color1=str(payload["color1"]),
            color2=str(payload["color2"]),
            keep_original_color1=bool(payload.get("keep_original_color1", False)),
            keep_original_color2=bool(payload.get("keep_original_color2", False)),
            export_mode=str(payload["export_mode"]),
            dpi=int(payload["dpi"]),
            blend_mode=str(payload["blend_mode"]),
            enhance_thin_lines=bool(payload["enhance_thin_lines"]),
        )
        warn = ""
        if n1 != n2:
            warn = f"Page count mismatch (Layer 1: {n1} page(s), Layer 2: {n2} page(s); exported {pages} page(s))"
        return BatchJobResult(
            base_name=base_name,
            rel_output=rel_output,
            output_path=output_path,
            status="ok",
            pages=pages,
            pages_1=n1,
            pages_2=n2,
            warning=warn,
        )
    except Exception as exc:
        return BatchJobResult(
            base_name=base_name,
            rel_output=rel_output,
            output_path=output_path,
            status="error",
            error=str(exc),
        )


def write_batch_report_txt(
    output_dir: str,
    config: BatchConfig,
    scan: BatchScanResult,
    results: List[BatchJobResult],
    elapsed_sec: float,
    cancelled: bool = False,
) -> str:
    """Write a readable UTF-8 summary report listing unmatched files, page warnings, and errors."""
    os.makedirs(output_dir, exist_ok=True)
    report_path = os.path.join(output_dir, "batch_overlay_report.txt")

    ok_list = [r for r in results if r.status == "ok"]
    skip_list = [r for r in results if r.status == "skipped"]
    err_list = [r for r in results if r.status == "error"]
    warn_list = [r for r in ok_list if r.warning]

    if config.mode == "single_folder":
        s1, s2 = (config.suffix_b, config.suffix_a) if config.swapped else (config.suffix_a, config.suffix_b)
        mode_desc = f"Single Folder Suffix ({s1} + {s2}) — {config.input_dir_1}"
    else:
        d1, d2 = (config.input_dir_2, config.input_dir_1) if config.swapped else (config.input_dir_1, config.input_dir_2)
        mode_desc = f"Two Folders — Layer 1: {d1} | Layer 2: {d2}"

    lines: List[str] = [
        "=" * 72,
        "PDFOverlay — Batch Overlay Report",
        f"Timestamp : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Mode      : {mode_desc}",
        f"Output    : {output_dir}",
        f"Format    : {config.export_mode} ({config.dpi} DPI, blend={config.blend_mode})",
        f"Colors    : Layer 1 = {config.color1} | Layer 2 = {config.color2}",
        f"Status    : {'CANCELLED BY USER' if cancelled else 'COMPLETED'} in {elapsed_sec:.1f}s",
        f"Summary   : {len(ok_list)} Succeeded | {len(skip_list)} Skipped (Exists) | "
        f"{len(scan.unmatched)} Unmatched | {len(err_list)} Errors",
        "=" * 72,
        "",
    ]

    if scan.unmatched:
        lines.append(f"[UNMATCHED FILES — SKIPPED ({len(scan.unmatched)})]")
        for u in scan.unmatched:
            lines.append(f"  - {u.rel_path}  [{u.side}] — {u.reason}")
        lines.append("")
    else:
        lines.append("[UNMATCHED FILES — SKIPPED (0)]")
        lines.append("  (None — all scanned PDFs matched cleanly)")
        lines.append("")

    if warn_list:
        lines.append(f"[WARNINGS — PAGE COUNT MISMATCH ({len(warn_list)})]")
        for w in warn_list:
            lines.append(f"  - {w.rel_output}: {w.warning}")
        lines.append("")

    if err_list:
        lines.append(f"[ERRORS ({len(err_list)})]")
        for e in err_list:
            lines.append(f"  - {e.rel_output}: {e.error}")
        lines.append("")

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    return report_path
