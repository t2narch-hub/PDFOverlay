from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .batch_engine import (
    BatchConfig,
    BatchJobResult,
    BatchScanResult,
    collect_pdfs,
    recommended_worker_count,
    run_single_pair_job,
    scan_batch_pairs,
    write_batch_report_txt,
)
from .ui_widgets import FluentComboBox


class BatchOverlayWorker(QThread):
    """
    Background QThread coordinating multi-core ProcessPoolExecutor batch overlay across 1,000+ pairs.
    Keeps the Qt main window responsive while writing `<filename>_overlay.pdf` and `batch_overlay_report.txt`.
    """

    progress = Signal(int, int, str)  # (done_count, total_count, detail_text)
    finished_batch = Signal(dict)  # summary dict

    def __init__(
        self,
        config: BatchConfig,
        scan: BatchScanResult,
        max_workers: Optional[int] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.scan = scan
        self.max_workers = max_workers
        self._cancel_flag = False

    def request_cancel(self) -> None:
        self._cancel_flag = True

    def _build_payloads(self) -> List[Dict[str, Any]]:
        out_root = os.path.abspath(self.config.output_dir)
        payloads: List[Dict[str, Any]] = []
        for pair in self.scan.pairs:
            try:
                rel_out = os.path.relpath(pair.output_path, out_root)
            except Exception:
                rel_out = os.path.basename(pair.output_path)
            payloads.append({
                "base_name": pair.base_name,
                "rel_output": rel_out,
                "file1_path": pair.file1_path,
                "file2_path": pair.file2_path,
                "layer1_name": pair.layer1_name,
                "layer2_name": pair.layer2_name,
                "output_path": pair.output_path,
                "overwrite": self.config.overwrite,
                "color1": self.config.color1,
                "color2": self.config.color2,
                "keep_original_color1": self.config.keep_original_color1,
                "keep_original_color2": self.config.keep_original_color2,
                "export_mode": self.config.export_mode,
                "dpi": self.config.dpi,
                "blend_mode": self.config.blend_mode,
                "enhance_thin_lines": self.config.enhance_thin_lines,
            })
        return payloads

    def run(self) -> None:
        start_ts = time.monotonic()
        payloads = self._build_payloads()
        total = len(payloads)
        results: List[BatchJobResult] = []
        ok_cnt = 0
        skip_cnt = 0
        err_cnt = 0
        warn_cnt = 0

        workers = (
            max(1, int(self.max_workers))
            if self.max_workers is not None
            else recommended_worker_count(total)
        )

        def _record(res: BatchJobResult) -> None:
            nonlocal ok_cnt, skip_cnt, err_cnt, warn_cnt
            results.append(res)
            if res.status == "ok":
                ok_cnt += 1
                if res.warning:
                    warn_cnt += 1
            elif res.status == "skipped":
                skip_cnt += 1
            else:
                err_cnt += 1
            done = len(results)
            detail = f"✓ {ok_cnt} · ⏭ {skip_cnt} · ✕ {err_cnt}  |  {res.rel_output}"
            self.progress.emit(done, total, detail)

        use_pool = workers > 1 and total > 1
        if use_pool:
            try:
                ex = ProcessPoolExecutor(max_workers=workers)
                try:
                    # Submit in bounded window (workers * 4) so cancel stops quickly and RAM stays tiny
                    pending = set()
                    next_idx = 0
                    window = max(workers * 4, 8)
                    while (next_idx < total or pending) and not self._cancel_flag:
                        while next_idx < total and len(pending) < window and not self._cancel_flag:
                            pending.add(ex.submit(run_single_pair_job, payloads[next_idx]))
                            next_idx += 1
                        if not pending:
                            break
                        done_set, pending = wait(pending, timeout=0.15, return_when=FIRST_COMPLETED)
                        for fut in done_set:
                            try:
                                res = fut.result()
                            except Exception as exc:
                                res = BatchJobResult(
                                    base_name="unknown",
                                    rel_output="unknown",
                                    output_path="",
                                    status="error",
                                    error=str(exc),
                                )
                            _record(res)
                    if self._cancel_flag:
                        for fut in pending:
                            fut.cancel()
                        ex.shutdown(wait=False, cancel_futures=True)
                    else:
                        ex.shutdown(wait=True)
                except Exception:
                    ex.shutdown(wait=False, cancel_futures=True)
                    raise
            except Exception:
                # Fallback gracefully to sequential execution if multiprocessing pool cannot spawn
                done_paths = {r.output_path for r in results}
                for p in payloads:
                    if self._cancel_flag:
                        break
                    if p["output_path"] in done_paths:
                        continue
                    _record(run_single_pair_job(p))
        else:
            for p in payloads:
                if self._cancel_flag:
                    break
                _record(run_single_pair_job(p))

        elapsed = max(0.0, time.monotonic() - start_ts)
        report_path = ""
        try:
            report_path = write_batch_report_txt(
                output_dir=self.config.output_dir,
                config=self.config,
                scan=self.scan,
                results=results,
                elapsed_sec=elapsed,
                cancelled=self._cancel_flag,
            )
        except Exception:
            report_path = ""

        self.finished_batch.emit({
            "total": total,
            "ok": ok_cnt,
            "skipped": skip_cnt,
            "errors": err_cnt,
            "warnings": warn_cnt,
            "unmatched": len(self.scan.unmatched),
            "elapsed": elapsed,
            "cancelled": self._cancel_flag,
            "output_dir": self.config.output_dir,
            "report_path": report_path,
            "workers": workers,
        })


class _DirScanWorker(QThread):
    """Non-blocking background directory scanner for large 40,000+ file project trees / ACC drives."""

    progress = Signal(int, str)  # (seq, status_message)
    finished_scan = Signal(int, dict)  # (seq, {(abs_dir, recursive, abs_out): [(rel, full), ...]})

    def __init__(
        self,
        seq: int,
        targets: List[Tuple[str, str, bool, str]],  # [(label, root_dir, recursive, out_dir), ...]
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.seq = seq
        self.targets = targets
        self._cancel_flag = False

    def request_cancel(self) -> None:
        self._cancel_flag = True

    def run(self) -> None:
        results: Dict[Tuple[str, bool, str], List[Tuple[str, str]]] = {}
        for label, root_dir, recursive, out_dir in self.targets:
            if self._cancel_flag:
                return
            abs_dir = os.path.abspath(root_dir)
            abs_out = os.path.abspath(out_dir) if out_dir else ""
            cache_k = (os.path.normcase(abs_dir), bool(recursive), os.path.normcase(abs_out))
            self.progress.emit(self.seq, f"⏳ Scanning {label}...")
            pdfs = collect_pdfs(
                root_dir=root_dir,
                recursive=recursive,
                exclude_dir=abs_out,
                progress_cb=lambda cnt, lbl=label: self.progress.emit(
                    self.seq, f"⏳ Scanning {lbl}... ({cnt:,} PDFs found)"
                ),
                cancel_check=lambda: self._cancel_flag,
            )
            if self._cancel_flag:
                return
            results[cache_k] = pdfs
        self.finished_scan.emit(self.seq, results)


class BatchOverlayDialog(QDialog):
    """
    Configuration & live preview dialog for Batch Overlay (1,000+ PDF pairs).
    Supports:
    - Mode 1: 1 Folder (Suffix _A / _B)
    - Mode 2: 2 Folders (Smart Match)
    - Mode 3: Revision History (Auto Compare: Latest 2 Revs / First vs Latest / Both)
    Includes RAM-cached background directory scanning for 40,000+ file ACC/cloud trees.
    """

    MAX_PREVIEW_ROWS: int = 500

    def __init__(self, initial_config: Optional[BatchConfig] = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Batch Overlay — Overlay PDF Pairs in Bulk")
        self.setModal(True)
        self.resize(900, 680)

        cfg = initial_config or BatchConfig()
        self._mode: str = cfg.mode
        self._swapped: bool = cfg.swapped
        self._color1: str = cfg.color1
        self._color2: str = cfg.color2
        self._keep_orig1: bool = cfg.keep_original_color1
        self._keep_orig2: bool = cfg.keep_original_color2
        self._scan: BatchScanResult = BatchScanResult()
        self._dir_cache: Dict[Tuple[str, bool, str], List[Tuple[str, str]]] = {}
        self._scan_worker: Optional[_DirScanWorker] = None
        self._scan_seq: int = 0
        self._is_scanning: bool = False

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # --- Section 1: Pairing Mode & Folders ---
        hdr1 = QHBoxLayout()
        hdr1.setSpacing(6)
        lbl_s1 = QLabel("<b>1. Input Mode &amp; Folders</b>")
        lbl_s1.setStyleSheet("font-size: 12px; color: #0f172a;")
        hdr1.addWidget(lbl_s1)
        hdr1.addStretch()

        self.btn_mode_single = QPushButton("1 Folder (_A / _B)")
        self.btn_mode_single.setCheckable(True)
        self.btn_mode_two = QPushButton("2 Folders (Smart Match)")
        self.btn_mode_two.setCheckable(True)
        self.btn_mode_history = QPushButton("Revision History (Auto)")
        self.btn_mode_history.setCheckable(True)
        mode_grp = QButtonGroup(self)
        mode_grp.setExclusive(True)
        mode_grp.addButton(self.btn_mode_single)
        mode_grp.addButton(self.btn_mode_two)
        mode_grp.addButton(self.btn_mode_history)
        # Keep identical font-weight (600) in unchecked & checked states so button width NEVER clips on toggle!
        mode_qss = (
            "QPushButton { font-size: 11px; font-weight: 600; padding: 4px 14px; "
            "border: 1px solid #cbd5e1; border-radius: 5px; background: #ffffff; color: #334155; }"
            "QPushButton:hover { background: #f1f5f9; border-color: #94a3b8; }"
            "QPushButton:checked { background: #2563eb; border-color: #2563eb; color: #ffffff; }"
        )
        for btn in (self.btn_mode_single, self.btn_mode_two, self.btn_mode_history):
            btn.setStyleSheet(mode_qss)
            btn.setFixedHeight(26)
        self.btn_mode_single.setChecked(self._mode == "single_folder")
        self.btn_mode_two.setChecked(self._mode == "two_folders")
        self.btn_mode_history.setChecked(self._mode == "revision_history")
        self.btn_mode_single.clicked.connect(lambda: self._set_mode("single_folder"))
        self.btn_mode_two.clicked.connect(lambda: self._set_mode("two_folders"))
        self.btn_mode_history.clicked.connect(lambda: self._set_mode("revision_history"))
        hdr1.addWidget(self.btn_mode_single)
        hdr1.addWidget(self.btn_mode_two)
        hdr1.addWidget(self.btn_mode_history)
        root.addLayout(hdr1)

        in_card = QFrame()
        in_card.setStyleSheet(
            "QFrame { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 7px; }"
            "QLabel { border: none; background: transparent; font-size: 11px; color: #334155; }"
        )
        in_lay = QVBoxLayout(in_card)
        in_lay.setContentsMargins(10, 8, 10, 8)
        in_lay.setSpacing(6)

        # Row: Input Folder 1
        r_dir1 = QHBoxLayout()
        r_dir1.setSpacing(6)
        self.lbl_dir1 = QLabel("Input Folder:")
        self.lbl_dir1.setFixedWidth(98)
        r_dir1.addWidget(self.lbl_dir1)
        self.edit_dir1 = QLineEdit(cfg.input_dir_1)
        self.edit_dir1.setPlaceholderText("Select folder containing PDF drawings...")
        self.edit_dir1.editingFinished.connect(lambda: self._rescan(force_disk=False))
        r_dir1.addWidget(self.edit_dir1, 1)
        btn_b1 = QPushButton("Browse...")
        btn_b1.clicked.connect(lambda: self._browse_dir(self.edit_dir1, "Select Input Folder 1"))
        r_dir1.addWidget(btn_b1)
        in_lay.addLayout(r_dir1)

        # Mode 1 suffix row
        self.suffix_row_widget = QWidget()
        self.suffix_row_widget.setStyleSheet("background: transparent;")
        r_suf = QHBoxLayout(self.suffix_row_widget)
        r_suf.setContentsMargins(0, 0, 0, 0)
        r_suf.setSpacing(6)
        lbl_suf = QLabel("Suffixes:")
        lbl_suf.setFixedWidth(98)
        r_suf.addWidget(lbl_suf)
        r_suf.addWidget(QLabel("Side A:"))
        self.edit_suf_a = QLineEdit(cfg.suffix_a)
        self.edit_suf_a.setFixedWidth(90)
        self.edit_suf_a.textChanged.connect(self._on_params_changed)
        r_suf.addWidget(self.edit_suf_a)
        r_suf.addWidget(QLabel("Side B:"))
        self.edit_suf_b = QLineEdit(cfg.suffix_b)
        self.edit_suf_b.setFixedWidth(90)
        self.edit_suf_b.textChanged.connect(self._on_params_changed)
        r_suf.addWidget(self.edit_suf_b)
        lbl_hint = QLabel("Example: A101_A.pdf + A101_B.pdf → A101_overlay.pdf")
        lbl_hint.setStyleSheet("color: #64748b; font-size: 11px;")
        r_suf.addWidget(lbl_hint, 1)
        in_lay.addWidget(self.suffix_row_widget)

        # Mode 2 & Mode 3 second folder row (required for Mode 2, optional extra folder for Mode 3)
        self.dir2_row_widget = QWidget()
        self.dir2_row_widget.setStyleSheet("background: transparent;")
        r_dir2 = QHBoxLayout(self.dir2_row_widget)
        r_dir2.setContentsMargins(0, 0, 0, 0)
        r_dir2.setSpacing(6)
        self.lbl_dir2 = QLabel("Folder 2:")
        self.lbl_dir2.setFixedWidth(98)
        r_dir2.addWidget(self.lbl_dir2)
        self.edit_dir2 = QLineEdit(cfg.input_dir_2)
        self.edit_dir2.setPlaceholderText("Select second folder with matching PDF drawings...")
        self.edit_dir2.editingFinished.connect(lambda: self._rescan(force_disk=False))
        r_dir2.addWidget(self.edit_dir2, 1)
        self.btn_clear_dir2 = QPushButton("Clear")
        self.btn_clear_dir2.setFixedWidth(52)
        self.btn_clear_dir2.setToolTip("Clear optional 2nd folder (scan single project root only)")
        self.btn_clear_dir2.clicked.connect(self._clear_dir2)
        r_dir2.addWidget(self.btn_clear_dir2)
        btn_b2 = QPushButton("Browse...")
        btn_b2.clicked.connect(lambda: self._browse_dir(self.edit_dir2, "Select Folder 2"))
        r_dir2.addWidget(btn_b2)
        in_lay.addWidget(self.dir2_row_widget)

        # Mode 3 Compare Mode row (Latest 2 Revs / First vs Latest / Both)
        self.history_cmp_row_widget = QWidget()
        self.history_cmp_row_widget.setStyleSheet("background: transparent;")
        r_hc = QHBoxLayout(self.history_cmp_row_widget)
        r_hc.setContentsMargins(0, 0, 0, 0)
        r_hc.setSpacing(6)
        lbl_hc = QLabel("Compare:")
        lbl_hc.setFixedWidth(98)
        r_hc.addWidget(lbl_hc)
        self.cmb_history_cmp = FluentComboBox()
        self.cmb_history_cmp.addItem("Both: Latest 2 Revs + First vs Latest (2 subfolders)", "both")
        self.cmb_history_cmp.addItem("Latest 2 Revisions (Prev vs Latest, e.g. _D vs _E)", "latest_two")
        self.cmb_history_cmp.addItem("First vs Latest Revision (Cumulative, e.g. _- vs _E)", "first_vs_latest")
        idx_hc = self.cmb_history_cmp.findData(cfg.history_compare_mode)
        self.cmb_history_cmp.setCurrentIndex(idx_hc if idx_hc >= 0 else 0)
        self.cmb_history_cmp.setMinimumWidth(340)
        self.cmb_history_cmp.currentIndexChanged.connect(self._on_params_changed)
        r_hc.addWidget(self.cmb_history_cmp)
        lbl_hc_hint = QLabel("Groups all revs per drawing across subfolders & compares automatically")
        lbl_hc_hint.setStyleSheet("color: #64748b; font-size: 11px;")
        r_hc.addWidget(lbl_hc_hint, 1)
        in_lay.addWidget(self.history_cmp_row_widget)

        # Mode 2 & Mode 3 Match Rule row (Smart Recognize Revision / Delimiter / First N Chars / Exact + Ignore Subfolder Paths)
        self.match_rule_row_widget = QWidget()
        self.match_rule_row_widget.setStyleSheet("background: transparent;")
        r_mr = QHBoxLayout(self.match_rule_row_widget)
        r_mr.setContentsMargins(0, 0, 0, 0)
        r_mr.setSpacing(6)
        lbl_mr = QLabel("Match Rule:")
        lbl_mr.setFixedWidth(98)
        r_mr.addWidget(lbl_mr)

        self.cmb_match_rule = FluentComboBox()
        self.cmb_match_rule.addItem("Smart Recognize Revision (e.g. _-, _A, _6, _R01)", "smart_revision")
        self.cmb_match_rule.addItem("Cut Before Delimiter (e.g. _ or ' - ')", "delimiter")
        self.cmb_match_rule.addItem("First N Characters (Fixed Drawing No.)", "prefix_chars")
        self.cmb_match_rule.addItem("Exact Filename (100% Identical)", "exact")
        idx_mr = self.cmb_match_rule.findData(cfg.match_rule)
        self.cmb_match_rule.setCurrentIndex(idx_mr if idx_mr >= 0 else 0)
        self.cmb_match_rule.setMinimumWidth(315)
        self.cmb_match_rule.setToolTip(
            "Choose how drawing numbers & revisions are recognized:\n"
            "• Smart Recognize Revision: detects AEC revisions (_-, _A, _B, _5, _6, _R01, -RevA, [2], (Rev2), _C01)\n"
            "  and ranks them in natural order (_- < _0.._99 < _A.._Z).\n"
            "• Cut Before Delimiter: extracts drawing number before separator (e.g. '_' or ' - ').\n"
            "• First N Characters: matches fixed-length drawing numbers.\n"
            "• Exact Filename: requires identical filenames (2-folder mode)."
        )
        self.cmb_match_rule.currentIndexChanged.connect(self._on_match_rule_changed)
        r_mr.addWidget(self.cmb_match_rule)

        self.lbl_match_delim = QLabel("Delimiter:")
        self.edit_match_delim = QLineEdit(cfg.match_delimiter)
        self.edit_match_delim.setFixedWidth(64)
        self.edit_match_delim.setToolTip("Characters where the drawing number ends (e.g. '_' or ' - ')")
        self.edit_match_delim.textChanged.connect(self._on_params_changed)
        r_mr.addWidget(self.lbl_match_delim)
        r_mr.addWidget(self.edit_match_delim)

        self.lbl_match_prefix = QLabel("Chars:")
        self.spn_match_prefix = QSpinBox()
        self.spn_match_prefix.setRange(2, 200)
        self.spn_match_prefix.setValue(int(cfg.match_prefix_len))
        self.spn_match_prefix.setFixedWidth(62)
        self.spn_match_prefix.setToolTip("Number of leading characters to match (e.g. 25 for DPA-AR-DWG-BA-1100-B1-001)")
        self.spn_match_prefix.valueChanged.connect(self._on_params_changed)
        r_mr.addWidget(self.lbl_match_prefix)
        r_mr.addWidget(self.spn_match_prefix)

        self.chk_ignore_subfolders = QCheckBox("Ignore subfolder paths")
        self.chk_ignore_subfolders.setChecked(cfg.ignore_subfolders)
        self.chk_ignore_subfolders.setToolTip(
            "Match files by filename across different subfolder structures (keep 'Scan subfolders' checked to search inside subfolders)"
        )
        self.chk_ignore_subfolders.toggled.connect(self._on_params_changed)
        r_mr.addWidget(self.chk_ignore_subfolders)

        self.chk_history_filter_dir1 = QCheckBox("Only drawings in Target Folder")
        self.chk_history_filter_dir1.setChecked(cfg.history_filter_to_dir1)
        self.chk_history_filter_dir1.setToolTip(
            "When History Pool (Folder 2, e.g. full CN folder) is set, only compare drawings that exist in Target Folder (Folder 1).\n"
            "Uncheck to compare ALL drawings across both folders."
        )
        self.chk_history_filter_dir1.toggled.connect(self._on_params_changed)
        r_mr.addWidget(self.chk_history_filter_dir1)
        r_mr.addStretch()
        in_lay.addWidget(self.match_rule_row_widget)

        # Output Folder row
        r_out = QHBoxLayout()
        r_out.setSpacing(6)
        lbl_out = QLabel("Output Folder:")
        lbl_out.setFixedWidth(98)
        r_out.addWidget(lbl_out)
        self.edit_out = QLineEdit(cfg.output_dir)
        self.edit_out.setPlaceholderText("Where to auto-save <filename>_overlay.pdf & batch_overlay_report.txt...")
        self.edit_out.editingFinished.connect(lambda: self._rescan(force_disk=False))
        r_out.addWidget(self.edit_out, 1)
        btn_bout = QPushButton("Browse...")
        btn_bout.clicked.connect(lambda: self._browse_dir(self.edit_out, "Select Output Folder"))
        r_out.addWidget(btn_bout)
        in_lay.addLayout(r_out)

        # Checkboxes row
        r_opts = QHBoxLayout()
        r_opts.setSpacing(16)
        self.chk_recursive = QCheckBox("Scan subfolders && preserve folder structure in output")
        self.chk_recursive.setChecked(cfg.recursive)
        self.chk_recursive.toggled.connect(lambda _c: self._rescan(force_disk=False))
        r_opts.addWidget(self.chk_recursive)

        self.chk_overwrite = QCheckBox("Overwrite existing _overlay.pdf (unchecked = Skip / Resume)")
        self.chk_overwrite.setChecked(cfg.overwrite)
        self.chk_overwrite.toggled.connect(self._refresh_table)
        r_opts.addWidget(self.chk_overwrite)
        r_opts.addStretch()
        in_lay.addLayout(r_opts)
        root.addWidget(in_card)

        # --- Section 2: Layer Order, Colors & OCG Names + Swap ---
        hdr2 = QHBoxLayout()
        lbl_s2 = QLabel("<b>2. Overlay Order, Colors &amp; OCG Layer Names</b>")
        lbl_s2.setStyleSheet("font-size: 12px; color: #0f172a;")
        hdr2.addWidget(lbl_s2)
        hdr2.addStretch()
        lbl_fit_note = QLabel("Auto Fit Page-to-Page · Multi-page PDFs matched page-by-page")
        lbl_fit_note.setStyleSheet("font-size: 11px; color: #64748b;")
        hdr2.addWidget(lbl_fit_note)
        root.addLayout(hdr2)

        order_row = QHBoxLayout()
        order_row.setSpacing(8)

        # Layer 1 Card
        self.l1_box, self.lbl_l1_src, self.btn_col1, self.btn_orig1, self.edit_ocg1 = self._build_layer_box(
            badge="REF",
            badge_bg="#2563eb",
            badge_fg="#ffffff",
            color=self._color1,
            keep_orig=self._keep_orig1,
            ocg_override=cfg.ocg1_override,
            side=1,
        )
        order_row.addWidget(self.l1_box, 1)

        # Swap Button
        self.btn_swap = QPushButton("⇄\nSwap")
        self.btn_swap.setFixedSize(54, 62)
        self.btn_swap.setToolTip("Swap overlay order: Layer 1 (REF) ↔ Layer 2 (TOP)")
        self.btn_swap.setStyleSheet(
            "QPushButton { font-size: 11px; font-weight: 700; color: #1d4ed8; background: #eff6ff; "
            "border: 1px solid #93c5fd; border-radius: 7px; }"
            "QPushButton:hover { background: #dbeafe; }"
        )
        self.btn_swap.clicked.connect(self._on_swap_clicked)
        order_row.addWidget(self.btn_swap)

        # Layer 2 Card
        self.l2_box, self.lbl_l2_src, self.btn_col2, self.btn_orig2, self.edit_ocg2 = self._build_layer_box(
            badge="TOP",
            badge_bg="#e2e8f0",
            badge_fg="#334155",
            color=self._color2,
            keep_orig=self._keep_orig2,
            ocg_override=cfg.ocg2_override,
            side=2,
        )
        order_row.addWidget(self.l2_box, 1)
        root.addLayout(order_row)

        # --- Section 3: Output Export Mode ---
        exp_row = QHBoxLayout()
        exp_row.setSpacing(10)
        lbl_s3 = QLabel("<b>3. Output Format:</b>")
        lbl_s3.setStyleSheet("font-size: 12px; color: #0f172a;")
        exp_row.addWidget(lbl_s3)

        self.rad_vector = QRadioButton("Vector OCG (Crisp vectors, fastest)")
        self.rad_raster = QRadioButton("Raster OCG")
        self.rad_vector.setChecked(cfg.export_mode == "vector_ocg")
        self.rad_raster.setChecked(cfg.export_mode != "vector_ocg")
        self.rad_vector.toggled.connect(self._sync_export_controls)
        exp_row.addWidget(self.rad_vector)
        exp_row.addWidget(self.rad_raster)

        self.cmb_dpi = FluentComboBox()
        for d in (200, 300, 450):
            self.cmb_dpi.addItem(f"{d} DPI", d)
        idx_d = self.cmb_dpi.findData(cfg.dpi)
        self.cmb_dpi.setCurrentIndex(idx_d if idx_d >= 0 else 1)
        self.cmb_dpi.setFixedWidth(108)
        exp_row.addWidget(self.cmb_dpi)

        self.cmb_blend = FluentComboBox()
        self.cmb_blend.addItem("Multiply", "multiply")
        self.cmb_blend.addItem("Darken", "darken")
        idx_b = self.cmb_blend.findData(cfg.blend_mode)
        self.cmb_blend.setCurrentIndex(idx_b if idx_b >= 0 else 0)
        self.cmb_blend.setFixedWidth(112)
        exp_row.addWidget(self.cmb_blend)

        self.chk_thin = QCheckBox("Enhance thin lines")
        self.chk_thin.setChecked(cfg.enhance_thin_lines)
        exp_row.addWidget(self.chk_thin)
        exp_row.addStretch()
        root.addLayout(exp_row)

        # --- Section 4: Scan & Preview Tabs ---
        scan_hdr = QHBoxLayout()
        lbl_s4 = QLabel("<b>4. Pair Preview</b>")
        lbl_s4.setStyleSheet("font-size: 12px; color: #0f172a;")
        scan_hdr.addWidget(lbl_s4)

        self.lbl_scan_summary = QLabel("Select input folder(s) to scan pairs...")
        self.lbl_scan_summary.setStyleSheet("font-size: 11px; color: #475569;")
        scan_hdr.addWidget(self.lbl_scan_summary, 1)

        self.btn_rescan = QPushButton("↻ Rescan")
        self.btn_rescan.setFixedHeight(24)
        self.btn_rescan.setToolTip("Re-scan folders from disk (clears cached file list)")
        self.btn_rescan.clicked.connect(lambda: self._rescan(force_disk=True))
        scan_hdr.addWidget(self.btn_rescan)
        root.addLayout(scan_hdr)

        self.tabs = QTabWidget()
        self.tbl_matched = QTableWidget(0, 4)
        self.tbl_matched.setHorizontalHeaderLabels(["Layer 1 (REF)", "Layer 2 (TOP)", "Output File", "Status"])
        self._style_table(self.tbl_matched)
        self.tabs.addTab(self.tbl_matched, "Matched Pairs (0)")

        self.tbl_unmatched = QTableWidget(0, 3)
        self.tbl_unmatched.setHorizontalHeaderLabels(["Unmatched File (Will be logged to .txt)", "Side", "Reason"])
        self._style_table(self.tbl_unmatched)
        self.tabs.addTab(self.tbl_unmatched, "Unmatched — Skipped (0)")

        root.addWidget(self.tabs, 1)

        # --- Footer ---
        foot = QHBoxLayout()
        self.lbl_workers = QLabel("")
        self.lbl_workers.setStyleSheet("font-size: 11px; color: #64748b;")
        foot.addWidget(self.lbl_workers, 1)

        btn_close = QPushButton("Cancel")
        btn_close.setFixedHeight(32)
        btn_close.clicked.connect(self.reject)
        foot.addWidget(btn_close)

        self.btn_start = QPushButton("▶ Start Batch Overlay")
        self.btn_start.setFixedHeight(32)
        self.btn_start.setStyleSheet(
            "QPushButton { background: #2563eb; color: white; font-weight: 700; font-size: 12px; "
            "padding: 0 18px; border: none; border-radius: 6px; }"
            "QPushButton:hover { background: #1d4ed8; }"
            "QPushButton:disabled { background: #94a3b8; color: #f8fafc; }"
        )
        self.btn_start.clicked.connect(self._on_start_clicked)
        foot.addWidget(self.btn_start)
        root.addLayout(foot)

        self._set_mode(self._mode)
        self._sync_export_controls()

    def _style_table(self, tbl: QTableWidget) -> None:
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tbl.verticalHeader().setVisible(False)
        tbl.setAlternatingRowColors(True)
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        if tbl.columnCount() == 4:
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        else:
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

    def _build_layer_box(
        self,
        badge: str,
        badge_bg: str,
        badge_fg: str,
        color: str,
        keep_orig: bool,
        ocg_override: str,
        side: int,
    ) -> Tuple[QFrame, QLabel, QPushButton, QPushButton, QLineEdit]:
        box = QFrame()
        box.setStyleSheet("QFrame { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 7px; }")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(9, 7, 9, 7)
        lay.setSpacing(5)

        r1 = QHBoxLayout()
        r1.setSpacing(6)
        b_lbl = QLabel(badge)
        b_lbl.setStyleSheet(
            f"font-size: 10px; font-weight: 700; padding: 1px 6px; border-radius: 4px; "
            f"background: {badge_bg}; color: {badge_fg}; border: none;"
        )
        r1.addWidget(b_lbl)

        src_lbl = QLabel()
        src_lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #0f172a; border: none; background: transparent;")
        r1.addWidget(src_lbl, 1)

        btn_orig = QPushButton("Orig")
        btn_orig.setCheckable(True)
        btn_orig.setChecked(keep_orig)
        btn_orig.setFixedHeight(22)
        btn_orig.setToolTip("Keep original PDF colors instead of tinting")
        btn_orig.setStyleSheet(
            "QPushButton { font-size: 10px; padding: 0 6px; color: #334155; border: 1px solid #cbd5e1; border-radius: 4px; background: #ffffff; }"
            "QPushButton:checked { background: #fef3c7; border-color: #f59e0b; color: #92400e; font-weight: 600; }"
        )
        btn_orig.toggled.connect(lambda chk, s=side: self._on_orig_toggled(s, chk))
        r1.addWidget(btn_orig)

        btn_col = QPushButton()
        btn_col.setFixedSize(26, 22)
        btn_col.setToolTip("Choose overlay tint color")
        btn_col.clicked.connect(lambda _=False, s=side: self._pick_color(s))
        r1.addWidget(btn_col)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.setSpacing(5)
        lbl_ocg = QLabel("OCG Name:")
        lbl_ocg.setStyleSheet("font-size: 11px; color: #475569; border: none; background: transparent;")
        r2.addWidget(lbl_ocg)
        edit_ocg = QLineEdit(ocg_override)
        edit_ocg.setPlaceholderText("Auto (smart from filename / folder)")
        edit_ocg.textChanged.connect(self._on_params_changed)
        r2.addWidget(edit_ocg, 1)
        lay.addLayout(r2)

        self._style_color_btn(btn_col, color, keep_orig)
        return (box, src_lbl, btn_col, btn_orig, edit_ocg)

    @staticmethod
    def _style_color_btn(btn: QPushButton, hex_col: str, keep_orig: bool) -> None:
        if keep_orig:
            btn.setStyleSheet(
                "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #ef4444, stop:0.5 #22c55e, stop:1 #3b82f6); "
                "border: 1px solid #9ca3af; border-radius: 4px; }"
            )
        else:
            btn.setStyleSheet(f"QPushButton {{ background: {hex_col}; border: 1px solid #475569; border-radius: 4px; }}")

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        is_single = (mode == "single_folder")
        is_two = (mode == "two_folders")
        is_hist = (mode == "revision_history")

        self.btn_mode_single.setChecked(is_single)
        self.btn_mode_two.setChecked(is_two)
        self.btn_mode_history.setChecked(is_hist)

        self.suffix_row_widget.setVisible(is_single)
        self.dir2_row_widget.setVisible(is_two or is_hist)
        self.btn_clear_dir2.setVisible(is_hist)
        self.history_cmp_row_widget.setVisible(is_hist)
        self.match_rule_row_widget.setVisible(is_two or is_hist)
        self.chk_ignore_subfolders.setVisible(is_two)
        self.chk_history_filter_dir1.setVisible(is_hist)

        if is_single:
            self.lbl_dir1.setText("Input Folder:")
            self.edit_dir1.setPlaceholderText("Select folder containing PDF drawings...")
        elif is_two:
            self.lbl_dir1.setText("Folder 1:")
            self.edit_dir1.setPlaceholderText("Select first folder (e.g. older transmittal)...")
            self.lbl_dir2.setText("Folder 2:")
            self.edit_dir2.setPlaceholderText("Select second folder with matching PDF drawings...")
        else:
            self.lbl_dir1.setText("Target Folder:")
            self.edit_dir1.setPlaceholderText("Select target drawings folder (or single project root)...")
            self.lbl_dir2.setText("History Pool:")
            self.edit_dir2.setPlaceholderText("Optional: full project/CN folder to look up older & newer revisions...")

        self._sync_match_rule_controls()
        self._update_layer_labels()
        self._rescan(force_disk=False)

    def _clear_dir2(self) -> None:
        self.edit_dir2.setText("")
        self._rescan(force_disk=False)

    def _sync_match_rule_controls(self) -> None:
        rule = str(self.cmb_match_rule.currentData() or "smart_revision")
        is_delim = (rule == "delimiter")
        is_pref = (rule == "prefix_chars")
        self.lbl_match_delim.setVisible(is_delim)
        self.edit_match_delim.setVisible(is_delim)
        self.lbl_match_prefix.setVisible(is_pref)
        self.spn_match_prefix.setVisible(is_pref)

    def _on_match_rule_changed(self) -> None:
        self._sync_match_rule_controls()
        self._rescan(force_disk=False)

    def _sync_export_controls(self) -> None:
        self.cmb_dpi.setEnabled(self.rad_raster.isChecked())

    def _browse_dir(self, target_edit: QLineEdit, title: str) -> None:
        start_dir = target_edit.text().strip() or os.path.expanduser("~")
        chosen = QFileDialog.getExistingDirectory(self, title, start_dir)
        if chosen:
            target_edit.setText(chosen)
            if target_edit is self.edit_dir1 and not self.edit_out.text().strip():
                self.edit_out.setText(os.path.join(chosen, "Overlay_Output"))
            self._rescan(force_disk=False)

    def _pick_color(self, side: int) -> None:
        cur = self._color1 if side == 1 else self._color2
        col = QColorDialog.getColor(QColor(cur), self, f"Select Layer {side} Color")
        if col.isValid():
            if side == 1:
                self._color1 = col.name()
                self._keep_orig1 = False
                self.btn_orig1.setChecked(False)
                self._style_color_btn(self.btn_col1, self._color1, False)
            else:
                self._color2 = col.name()
                self._keep_orig2 = False
                self.btn_orig2.setChecked(False)
                self._style_color_btn(self.btn_col2, self._color2, False)

    def _on_orig_toggled(self, side: int, checked: bool) -> None:
        if side == 1:
            self._keep_orig1 = checked
            self._style_color_btn(self.btn_col1, self._color1, checked)
        else:
            self._keep_orig2 = checked
            self._style_color_btn(self.btn_col2, self._color2, checked)

    def _on_swap_clicked(self) -> None:
        self._swapped = not self._swapped
        self._color1, self._color2 = self._color2, self._color1
        self._keep_orig1, self._keep_orig2 = self._keep_orig2, self._keep_orig1
        self.btn_orig1.blockSignals(True)
        self.btn_orig2.blockSignals(True)
        self.btn_orig1.setChecked(self._keep_orig1)
        self.btn_orig2.setChecked(self._keep_orig2)
        self.btn_orig1.blockSignals(False)
        self.btn_orig2.blockSignals(False)
        self._style_color_btn(self.btn_col1, self._color1, self._keep_orig1)
        self._style_color_btn(self.btn_col2, self._color2, self._keep_orig2)

        t1, t2 = self.edit_ocg1.text(), self.edit_ocg2.text()
        self.edit_ocg1.blockSignals(True)
        self.edit_ocg2.blockSignals(True)
        self.edit_ocg1.setText(t2)
        self.edit_ocg2.setText(t1)
        self.edit_ocg1.blockSignals(False)
        self.edit_ocg2.blockSignals(False)
        self._update_layer_labels()
        self._rescan(force_disk=False)

    def _on_params_changed(self) -> None:
        self._update_layer_labels()
        self._rescan(force_disk=False)

    def _update_layer_labels(self) -> None:
        if self._mode == "single_folder":
            sa = self.edit_suf_a.text().strip() or "_A"
            sb = self.edit_suf_b.text().strip() or "_B"
            s1, s2 = (sb, sa) if self._swapped else (sa, sb)
            self.lbl_l1_src.setText(f"Layer 1 (Bottom — suffix '{s1}')")
            self.lbl_l2_src.setText(f"Layer 2 (Top — suffix '{s2}')")
            self.edit_ocg1.setPlaceholderText(f"Auto (filename ending with {s1})")
            self.edit_ocg2.setPlaceholderText(f"Auto (filename ending with {s2})")
        elif self._mode == "revision_history":
            if self._swapped:
                self.lbl_l1_src.setText("Layer 1 (Bottom — Newer Rev: Latest)")
                self.lbl_l2_src.setText("Layer 2 (Top — Older Rev: Prev / First)")
            else:
                self.lbl_l1_src.setText("Layer 1 (Bottom — Older Rev: Prev / First)")
                self.lbl_l2_src.setText("Layer 2 (Top — Newer Rev: Latest)")
            self.edit_ocg1.setPlaceholderText("Auto (filename + revision)")
            self.edit_ocg2.setPlaceholderText("Auto (filename + revision)")
        else:
            d1 = os.path.basename(os.path.normpath(self.edit_dir1.text().strip())) if self.edit_dir1.text().strip() else "Folder 1"
            d2 = os.path.basename(os.path.normpath(self.edit_dir2.text().strip())) if self.edit_dir2.text().strip() else "Folder 2"
            f1, f2 = (d2, d1) if self._swapped else (d1, d2)
            self.lbl_l1_src.setText(f"Layer 1 (Bottom — {f1})")
            self.lbl_l2_src.setText(f"Layer 2 (Top — {f2})")
            self.edit_ocg1.setPlaceholderText(f"Auto ({f1})")
            self.edit_ocg2.setPlaceholderText(f"Auto ({f2})")

    def build_config(self) -> BatchConfig:
        return BatchConfig(
            mode=self._mode,
            input_dir_1=self.edit_dir1.text().strip(),
            input_dir_2=self.edit_dir2.text().strip(),
            suffix_a=self.edit_suf_a.text().strip() or "_A",
            suffix_b=self.edit_suf_b.text().strip() or "_B",
            match_rule=str(self.cmb_match_rule.currentData() or "smart_revision"),
            match_delimiter=self.edit_match_delim.text() or "_",
            match_prefix_len=int(self.spn_match_prefix.value()),
            ignore_subfolders=self.chk_ignore_subfolders.isChecked(),
            history_compare_mode=str(self.cmb_history_cmp.currentData() or "both"),
            history_filter_to_dir1=self.chk_history_filter_dir1.isChecked(),
            output_dir=self.edit_out.text().strip(),
            recursive=self.chk_recursive.isChecked(),
            overwrite=self.chk_overwrite.isChecked(),
            swapped=self._swapped,
            color1=self._color1,
            color2=self._color2,
            keep_original_color1=self._keep_orig1,
            keep_original_color2=self._keep_orig2,
            ocg1_override=self.edit_ocg1.text().strip(),
            ocg2_override=self.edit_ocg2.text().strip(),
            export_mode="vector_ocg" if self.rad_vector.isChecked() else "raster_ocg",
            dpi=int(self.cmb_dpi.currentData()),
            blend_mode=str(self.cmb_blend.currentData()),
            enhance_thin_lines=self.chk_thin.isChecked(),
        )

    def _cache_key(self, root_dir: str, recursive: bool, out_dir: str) -> Tuple[str, bool, str]:
        abs_dir = os.path.normcase(os.path.abspath(root_dir))
        abs_out = os.path.normcase(os.path.abspath(out_dir)) if out_dir else ""
        return (abs_dir, bool(recursive), abs_out)

    def _cancel_scan_worker(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.request_cancel()
            self._scan_worker.wait(1500)
        self._scan_worker = None
        self._is_scanning = False

    def _rescan(self, force_disk: bool = False) -> None:
        self._update_layer_labels()
        cfg = self.build_config()
        if force_disk:
            self._dir_cache.clear()

        # Determine which input directories need disk collection
        targets: List[Tuple[str, str, bool, str]] = []
        if cfg.input_dir_1 and os.path.isdir(cfg.input_dir_1):
            k1 = self._cache_key(cfg.input_dir_1, cfg.recursive, cfg.output_dir)
            if k1 not in self._dir_cache:
                lbl1 = "Project Folder" if cfg.mode == "revision_history" else "Folder 1"
                targets.append((lbl1, cfg.input_dir_1, cfg.recursive, cfg.output_dir))
        if cfg.mode in ("two_folders", "revision_history") and cfg.input_dir_2 and os.path.isdir(cfg.input_dir_2):
            k2 = self._cache_key(cfg.input_dir_2, cfg.recursive, cfg.output_dir)
            if k2 not in self._dir_cache and all(
                os.path.normcase(os.path.abspath(t[1])) != os.path.normcase(os.path.abspath(cfg.input_dir_2))
                for t in targets
            ):
                targets.append(("Folder 2", cfg.input_dir_2, cfg.recursive, cfg.output_dir))

        if not targets:
            # Everything already in RAM cache -> re-pair instantly (< 0.1s even on 40,000 files)!
            self._run_match_from_cache(cfg)
            return

        # In headless offscreen tests run synchronously so callers get immediate results;
        # on live desktop run in a non-blocking background QThread so 40,000-file ACC scans never freeze UI!
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            for _lbl, root_dir, recursive, out_dir in targets:
                k = self._cache_key(root_dir, recursive, out_dir)
                self._dir_cache[k] = collect_pdfs(root_dir, recursive, exclude_dir=out_dir)
            self._run_match_from_cache(cfg)
            return

        self._cancel_scan_worker()
        self._scan_seq += 1
        seq = self._scan_seq
        self._is_scanning = True
        self.btn_start.setEnabled(False)
        self.lbl_scan_summary.setStyleSheet("font-size: 11px; color: #2563eb; font-weight: 600;")
        self.lbl_scan_summary.setText("⏳ Scanning folders in background...")

        worker = _DirScanWorker(seq=seq, targets=targets, parent=self)
        worker.progress.connect(self._on_dir_scan_progress)
        worker.finished_scan.connect(self._on_dir_scan_finished)
        self._scan_worker = worker
        worker.start()

    def _on_dir_scan_progress(self, seq: int, msg: str) -> None:
        if seq != self._scan_seq:
            return
        self.lbl_scan_summary.setText(msg)

    def _on_dir_scan_finished(self, seq: int, results: dict) -> None:
        if seq != self._scan_seq:
            return
        self._dir_cache.update(results)
        self._is_scanning = False
        self._scan_worker = None
        self._run_match_from_cache(self.build_config())

    def _run_match_from_cache(self, cfg: BatchConfig) -> None:
        p1: Optional[List[Tuple[str, str]]] = None
        p2: Optional[List[Tuple[str, str]]] = None
        if cfg.input_dir_1 and os.path.isdir(cfg.input_dir_1):
            p1 = self._dir_cache.get(self._cache_key(cfg.input_dir_1, cfg.recursive, cfg.output_dir))
        else:
            p1 = []
        if cfg.mode in ("two_folders", "revision_history"):
            if cfg.input_dir_2 and os.path.isdir(cfg.input_dir_2):
                p2 = self._dir_cache.get(self._cache_key(cfg.input_dir_2, cfg.recursive, cfg.output_dir))
            else:
                p2 = []
        self._scan = scan_batch_pairs(cfg, prefetched_pdfs_1=p1, prefetched_pdfs_2=p2)
        self._refresh_table()

    def _refresh_table(self) -> None:
        pairs = self._scan.pairs
        unmatched = self._scan.unmatched
        overwrite = self.chk_overwrite.isChecked()
        skip_cnt = sum(1 for p in pairs if p.output_exists and not overwrite)
        run_cnt = len(pairs) - skip_cnt

        self.tabs.setTabText(0, f"Matched Pairs ({len(pairs):,})")
        self.tabs.setTabText(1, f"Unmatched — Skipped ({len(unmatched):,})")

        # Populate Matched table (capped to MAX_PREVIEW_ROWS for instant UI even with 5,000+ pairs)
        shown_pairs = pairs[: self.MAX_PREVIEW_ROWS]
        extra = len(pairs) - len(shown_pairs)
        self.tbl_matched.setRowCount(len(shown_pairs) + (1 if extra > 0 else 0))
        for row, p in enumerate(shown_pairs):
            self.tbl_matched.setItem(row, 0, QTableWidgetItem(os.path.basename(p.file1_path)))
            self.tbl_matched.setItem(row, 1, QTableWidgetItem(os.path.basename(p.file2_path)))
            rel_out = os.path.join(p.rel_dir, os.path.basename(p.output_path)) if p.rel_dir and p.rel_dir != "." else os.path.basename(p.output_path)
            self.tbl_matched.setItem(row, 2, QTableWidgetItem(rel_out))
            if p.output_exists and not overwrite:
                st_item = QTableWidgetItem("Exists (Skip)")
                st_item.setForeground(QColor("#64748b"))
            elif p.output_exists and overwrite:
                st_item = QTableWidgetItem("Overwrite")
                st_item.setForeground(QColor("#d97706"))
            else:
                st_item = QTableWidgetItem("Ready")
                st_item.setForeground(QColor("#16a34a"))
            self.tbl_matched.setItem(row, 3, st_item)

        if extra > 0:
            note = QTableWidgetItem(f"... and {extra:,} more matched pair(s) (all {len(pairs):,} will be processed)")
            note.setForeground(QColor("#64748b"))
            self.tbl_matched.setItem(len(shown_pairs), 0, note)

        # Populate Unmatched table
        shown_unm = unmatched[: self.MAX_PREVIEW_ROWS]
        extra_u = len(unmatched) - len(shown_unm)
        self.tbl_unmatched.setRowCount(len(shown_unm) + (1 if extra_u > 0 else 0))
        for row, u in enumerate(shown_unm):
            self.tbl_unmatched.setItem(row, 0, QTableWidgetItem(u.rel_path))
            self.tbl_unmatched.setItem(row, 1, QTableWidgetItem(u.side))
            self.tbl_unmatched.setItem(row, 2, QTableWidgetItem(u.reason))
        if extra_u > 0:
            note_u = QTableWidgetItem(f"... and {extra_u:,} more unmatched file(s) (all logged to batch_overlay_report.txt)")
            note_u.setForeground(QColor("#64748b"))
            self.tbl_unmatched.setItem(len(shown_unm), 0, note_u)

        workers = recommended_worker_count(max(1, run_cnt))
        if (
            self._mode == "two_folders"
            and len(pairs) == 0
            and len(unmatched) > 0
            and not self.chk_ignore_subfolders.isChecked()
        ):
            self.lbl_scan_summary.setStyleSheet("font-size: 11px; color: #b45309; font-weight: 600;")
            self.lbl_scan_summary.setText(
                f"Found 0 matched pairs · {len(unmatched):,} unmatched — Different subfolder layouts? Try checking 'Ignore subfolder paths'!"
            )
        else:
            self.lbl_scan_summary.setStyleSheet("font-size: 11px; color: #475569;")
            self.lbl_scan_summary.setText(
                f"Found {len(pairs):,} matched pair(s) ({run_cnt:,} to process, {skip_cnt:,} skip) · {len(unmatched):,} unmatched"
            )

        self.lbl_workers.setText(
            f"Auto Multi-Core: {workers} worker process(es) · Runs in background with Floating Progress Card"
        )
        has_out = bool(self.edit_out.text().strip())
        self.btn_start.setEnabled(not self._is_scanning and len(pairs) > 0 and has_out)
        self.btn_start.setText(
            f"▶ Start Batch Overlay ({len(pairs):,} pairs)" if pairs else "▶ Start Batch Overlay"
        )

    def _on_start_clicked(self) -> None:
        if self._is_scanning:
            return
        # Re-evaluate from RAM cache (instant) so output_exists flags are fresh without re-walking disk
        self._run_match_from_cache(self.build_config())
        if not self._scan.pairs or not self.edit_out.text().strip():
            return
        self.accept()

    def closeEvent(self, event) -> None:
        self._cancel_scan_worker()
        super().closeEvent(event)

    def reject(self) -> None:
        self._cancel_scan_worker()
        super().reject()

    def get_config_and_scan(self) -> Tuple[BatchConfig, BatchScanResult]:
        return (self.build_config(), self._scan)
