from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .pdf_exporter import export_overlay_pair_pdf


# Regex patterns for Smart AEC Revision Stripping (Aconex / ACC / BIM360 / ISO 19650 / CAD)
# 1. Trailing bracketed revision/status tags: [6], [R01], (Rev 2), (AFC)
_RE_BRACKET_REV = re.compile(
    r"[\s_-]*(?:\[(?:r(?:ev)?[\s._-]*)?[a-z0-9]{1,5}\]|\((?:r(?:ev)?[\s._-]*|v)?[a-z0-9]{1,5}\))$",
    re.IGNORECASE,
)
# 2. Explicit revision keyword or ISO 19650 status/revision suffix (applied once)
_RE_EXPLICIT_REV = re.compile(
    r"(?:[\s_-]+(?:rev(?:ision)?[\s._-]*[a-z0-9]{1,3}|r\d{1,3}[a-z]?|v\d{1,3})|_+[cpt]\d{1,2})$",
    re.IGNORECASE,
)
# 3. Underscore revision suffix: _-, _0, _5, _6, _07, _A, _B (underscore only — preserves -001 sheet numbers!)
_RE_UNDERSCORE_REV = re.compile(
    r"_+(?:\d{1,2}|[a-z]|-)$",
    re.IGNORECASE,
)


@dataclass
class BatchConfig:
    mode: str = "single_folder"  # "single_folder" or "two_folders"
    input_dir_1: str = ""
    input_dir_2: str = ""
    suffix_a: str = "_A"
    suffix_b: str = "_B"
    match_rule: str = "smart_revision"  # "smart_revision", "delimiter", "prefix_chars", "exact"
    match_delimiter: str = "_"
    match_prefix_len: int = 25
    ignore_subfolders: bool = False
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


def normalize_match_key(
    stem: str,
    match_rule: str = "smart_revision",
    delimiter: str = "_",
    prefix_len: int = 25,
) -> str:
    """
    Extract a normalized drawing match key from a PDF filename stem (without .pdf).
    Rules:
    - "exact": keep full stem as-is
    - "smart_revision": strip trailing AEC revision tokens (_-, _6, _A, _R01, -RevA, [2], (Rev2), _C01)
      while preserving hyphenated drawing numbers like DPA-AR-DWG-BA-1100-B1-001
    - "delimiter": keep text before first occurrence of `delimiter` (e.g. '_' or ' - ')
    - "prefix_chars": keep first `prefix_len` characters (trimming trailing separator)
    """
    raw = stem.strip()
    if not raw or match_rule == "exact":
        return raw

    if match_rule == "delimiter":
        delim = delimiter or "_"
        if delim in raw:
            left = raw.split(delim, 1)[0].rstrip(" _-.").lstrip(" .")
            if left:
                return left
        return raw

    if match_rule == "prefix_chars":
        n = max(1, int(prefix_len))
        cut = raw[:n].rstrip(" _-.").lstrip(" .")
        return cut or raw

    # Default: "smart_revision"
    s = raw
    # Pass 1: optional trailing bracketed revision/status tag
    m_br = _RE_BRACKET_REV.search(s)
    if m_br and m_br.start() >= 2:
        s = s[: m_br.start()].rstrip(" _-.")

    # Pass 2: strip at most ONE trailing revision suffix (explicit keyword or _- / _<1-2 digits/letter>)
    m_exp = _RE_EXPLICIT_REV.search(s)
    if m_exp and m_exp.start() >= 2:
        s = s[: m_exp.start()].rstrip(" _-.")
    else:
        m_us = _RE_UNDERSCORE_REV.search(s)
        if m_us and m_us.start() >= 2:
            s = s[: m_us.start()].rstrip(" _-.")

    return s or raw


def _revision_sort_key(stem: str, base_key: str) -> Tuple[int, int, str, str]:
    """
    Natural AEC revision ranking key (higher tuple = newer revision):
      unrevised / _-  <  numeric (_0, _1, ..., _10)  <  alphabetic (_A, _B, ..., _AA)  <  mixed
    """
    if base_key and stem.lower().startswith(base_key.lower()):
        rem = stem[len(base_key):]
    else:
        rem = stem

    tok = rem.strip(" _[]()")
    if not tok or tok in ("-", "--"):
        return (0, 0, "", stem.lower())

    # Strip optional leading Rev/R/Ver/V/C/P/T keyword when followed by revision number/letter
    m_kw = re.match(r"^(?:rev(?:ision)?|ver|r|v|c|p|t)[\s._-]*([a-z0-9-]+)$", tok, re.IGNORECASE)
    if m_kw and not (len(tok) <= 2 and tok.isalpha()):
        tok = m_kw.group(1)

    if tok in ("-", "--"):
        return (0, 0, "", stem.lower())
    if tok.isdigit():
        return (1, int(tok), "", stem.lower())
    if tok.isalpha():
        return (2, len(tok), tok.upper(), stem.lower())
    # Alphanumeric fallback (e.g. 1A, 2B) — zero-pad digits for natural comparison
    nat = re.sub(r"\d+", lambda m: m.group(0).zfill(6), tok.upper())
    return (3, len(nat), nat, stem.lower())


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
    safe_stem = re.sub(r'[<>:"/\\|?*]+', "_", base_stem.strip()).rstrip(" _-.") or "overlay"
    fname = f"{safe_stem}_overlay.pdf"
    if not output_dir:
        return os.path.join(rel_dir, fname) if rel_dir and rel_dir != "." else fname
    if rel_dir and rel_dir != ".":
        return os.path.join(output_dir, rel_dir, fname)
    return os.path.join(output_dir, fname)


def _pick_latest_revision_index(
    indices: List[int],
    entries: List[Dict[str, Any]],
    dir_label: str,
    unmatched_out: List[BatchUnmatched],
) -> int:
    """
    When a single folder contains multiple revisions of the same drawing (e.g. _A and _B),
    select the newest revision and record older ones in unmatched_out as superseded.
    """
    if len(indices) == 1:
        return indices[0]
    ranked = sorted(
        indices,
        key=lambda idx: _revision_sort_key(entries[idx]["stem"], entries[idx]["norm_key"]),
        reverse=True,
    )
    winner = ranked[0]
    winner_name = os.path.basename(entries[winner]["full"])
    for loser in ranked[1:]:
        unmatched_out.append(
            BatchUnmatched(
                rel_path=entries[loser]["rel"],
                full_path=entries[loser]["full"],
                side=f"Older rev in {dir_label}",
                reason=f"Superseded by newer revision '{winner_name}'",
            )
        )
    return winner


def scan_batch_pairs(config: BatchConfig) -> BatchScanResult:
    """
    Scan input folder(s) and pair PDFs according to config.mode:
    - "single_folder": split files by case-insensitive suffix_a and suffix_b (skipping *_overlay.pdf)
    - "two_folders": match files using config.match_rule (smart_revision / delimiter / prefix_chars / exact)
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

    # Mode 2: Two separate folders — 3-stage smart pairing:
    # Stage 1: Exact filename matches first
    # Stage 2: Distinct-sheet collision protection (e.g. Sheet_01 + Sheet_02 vs Sheet_01_6 + Sheet_02_6)
    # Stage 3: Normalized key matches with automatic Latest-Revision selection (e.g. _B > _A > _-)
    pdfs_1 = _collect_pdfs(config.input_dir_1, config.recursive, exclude_dir=out_dir)
    pdfs_2 = _collect_pdfs(config.input_dir_2, config.recursive, exclude_dir=out_dir)

    dir1_label = os.path.basename(os.path.normpath(config.input_dir_1)) if config.input_dir_1 else "Folder_1"
    dir2_label = os.path.basename(os.path.normpath(config.input_dir_2)) if config.input_dir_2 else "Folder_2"
    if dir1_label == dir2_label:
        dir1_label = f"{dir1_label}_1"
        dir2_label = f"{dir2_label}_2"

    def _make_entries(pdfs: List[Tuple[str, str]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for rel, full in pdfs:
            scope_dir = "" if config.ignore_subfolders else os.path.normcase(os.path.dirname(rel))
            stem = os.path.splitext(os.path.basename(rel))[0]
            norm_key = normalize_match_key(
                stem,
                match_rule=config.match_rule,
                delimiter=config.match_delimiter,
                prefix_len=config.match_prefix_len,
            )
            out.append({
                "rel": rel,
                "full": full,
                "stem": stem,
                "norm_key": norm_key,
                "exact_k": (scope_dir, stem.lower()),
                "norm_k": (scope_dir, norm_key.lower()),
            })
        return out

    e1 = _make_entries(pdfs_1)
    e2 = _make_entries(pdfs_2)
    used_1: set[int] = set()
    used_2: set[int] = set()
    matched_idx_pairs: List[Tuple[int, int, str]] = []  # (idx1, idx2, clean_base_name)

    # Stage 1: Exact filename matches
    ex1_map: Dict[Tuple[str, str], List[int]] = {}
    ex2_map: Dict[Tuple[str, str], List[int]] = {}
    for i, item in enumerate(e1):
        ex1_map.setdefault(item["exact_k"], []).append(i)
    for j, item in enumerate(e2):
        ex2_map.setdefault(item["exact_k"], []).append(j)

    for ek in sorted(set(ex1_map.keys()) & set(ex2_map.keys())):
        i = ex1_map[ek][0]
        j = ex2_map[ek][0]
        used_1.add(i)
        used_2.add(j)
        # If exact match also has a revision suffix (rare), keep stem as base_name
        matched_idx_pairs.append((i, j, e1[i]["stem"]))

    # Helper to build norm_k buckets from still-unused items
    def _unused_norm_buckets(entries: List[Dict[str, Any]], used: set[int]) -> Dict[Tuple[str, str], List[int]]:
        b: Dict[Tuple[str, str], List[int]] = {}
        for idx, item in enumerate(entries):
            if idx not in used:
                b.setdefault(item["norm_k"], []).append(idx)
        return b

    # Stage 2: Distinct-sheet collision protection
    # If multiple files in Folder 1 share a norm_k (e.g. Sheet_01 & Sheet_02 -> Sheet),
    # check if their exact_k matches a norm_k in Folder 2 (e.g. Sheet_01_6 -> Sheet_01).
    if config.match_rule != "exact":
        nb1 = _unused_norm_buckets(e1, used_1)
        nb2 = _unused_norm_buckets(e2, used_2)
        for nk, idxs1 in list(nb1.items()):
            if len(idxs1) <= 1:
                continue
            if any(e1[i]["exact_k"] in nb2 for i in idxs1):
                for i in idxs1:
                    ek = e1[i]["exact_k"]
                    cands2 = [j for j in nb2.get(ek, []) if j not in used_2]
                    if cands2:
                        w2 = _pick_latest_revision_index(cands2, e2, dir2_label, scan.unmatched)
                        used_1.add(i)
                        for j in cands2:
                            used_2.add(j)
                        matched_idx_pairs.append((i, w2, e1[i]["stem"]))

        nb1 = _unused_norm_buckets(e1, used_1)
        nb2 = _unused_norm_buckets(e2, used_2)
        for nk, idxs2 in list(nb2.items()):
            if len(idxs2) <= 1:
                continue
            if any(e2[j]["exact_k"] in nb1 for j in idxs2):
                for j in idxs2:
                    ek = e2[j]["exact_k"]
                    cands1 = [i for i in nb1.get(ek, []) if i not in used_1]
                    if cands1:
                        w1 = _pick_latest_revision_index(cands1, e1, dir1_label, scan.unmatched)
                        used_2.add(j)
                        for i in cands1:
                            used_1.add(i)
                        matched_idx_pairs.append((w1, j, e2[j]["stem"]))

    # Stage 3: Normalized key matching with Latest-Revision selection
    nb1 = _unused_norm_buckets(e1, used_1)
    nb2 = _unused_norm_buckets(e2, used_2)
    for nk in sorted(set(nb1.keys()) & set(nb2.keys())):
        idxs1 = nb1[nk]
        idxs2 = nb2[nk]
        w1 = _pick_latest_revision_index(idxs1, e1, dir1_label, scan.unmatched)
        w2 = _pick_latest_revision_index(idxs2, e2, dir2_label, scan.unmatched)
        for i in idxs1:
            used_1.add(i)
        for j in idxs2:
            used_2.add(j)
        matched_idx_pairs.append((w1, w2, e1[w1]["norm_key"]))

    # Build BatchPair list
    for i, j, base_stem in matched_idx_pairs:
        it1 = e1[i]
        it2 = e2[j]
        first_full, second_full = (it2["full"], it1["full"]) if config.swapped else (it1["full"], it2["full"])
        def_l1, def_l2 = (dir2_label, dir1_label) if config.swapped else (dir1_label, dir2_label)
        l1_name = config.ocg1_override.strip() or def_l1
        l2_name = config.ocg2_override.strip() or def_l2
        if l1_name == l2_name:
            l1_name = f"{l1_name} (1)"
            l2_name = f"{l2_name} (2)"
        ref_rel = it2["rel"] if config.swapped else it1["rel"]
        rel_dir = "" if config.ignore_subfolders else os.path.dirname(ref_rel)
        clean_base = base_stem.rstrip(" _-.") or base_stem
        out_path = _resolve_output_path(out_dir, rel_dir, clean_base)
        scan.pairs.append(
            BatchPair(
                rel_dir=rel_dir,
                base_name=clean_base,
                file1_path=first_full,
                file2_path=second_full,
                layer1_name=l1_name,
                layer2_name=l2_name,
                output_path=out_path,
                output_exists=bool(out_dir and os.path.exists(out_path)),
            )
        )

    # Stage 4: Remaining unmatched files
    for i, item in enumerate(e1):
        if i not in used_1:
            scan.unmatched.append(
                BatchUnmatched(
                    rel_path=item["rel"],
                    full_path=item["full"],
                    side=f"Only in {dir1_label}",
                    reason=f"No matching file in '{dir2_label}'",
                )
            )
    for j, item in enumerate(e2):
        if j not in used_2:
            scan.unmatched.append(
                BatchUnmatched(
                    rel_path=item["rel"],
                    full_path=item["full"],
                    side=f"Only in {dir2_label}",
                    reason=f"No matching file in '{dir1_label}'",
                )
            )

    scan.pairs.sort(key=lambda p: (p.rel_dir.lower(), p.base_name.lower()))
    scan.unmatched.sort(key=lambda u: (u.rel_path.lower(), u.side.lower()))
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
        rule_detail = config.match_rule
        if config.match_rule == "delimiter":
            rule_detail = f"delimiter='{config.match_delimiter}'"
        elif config.match_rule == "prefix_chars":
            rule_detail = f"first {config.match_prefix_len} chars"
        sub_flag = ", ignore_subfolders=True" if config.ignore_subfolders else ""
        mode_desc = f"Two Folders ({rule_detail}{sub_flag}) — Layer 1: {d1} | Layer 2: {d2}"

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
