
"""Desktop window and local data operations for SRAM Wafer Studio."""
from __future__ import annotations

from collections import defaultdict
from itertools import islice
from pathlib import Path
from threading import Lock, Thread
import json
import os
import sqlite3
import re
import base64
import binascii
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree
import sys

from engine import Config, MATCH_LABELS, MODES, csv_config, fbc_voltage_comparison, identity, load_wafer, match_counts_by_voltage, voltage_text
from workbook_settings import workbook_config
from workbook_results import read_existing
from exports import AUDIT_COLUMNS, MAPS, VMIN_COLUMNS, batch_name, compare_order, output_path, save_report, test_headers
from pattern_reports import save_pattern_report
from measurement import MeasurementConfig, paste_config, run_measurement
from lot_database import LotDatabase, lot_key

HERE = Path(__file__).resolve().parent
DEMO = HERE / "examples" / "sim128"
MEASUREMENT_DEMO = HERE / "examples" / "measurement"
LOT_DB = LotDatabase(HERE / "Lot_Data")
SETTINGS = HERE / "defaults.json"
PROFILES = HERE / "settings.local.json"
LOCK = Lock()
STATE = {"working": False, "message": "", "error": "", "output": [], "warnings": [], "wafer": None}


def get_settings():
    defaults = json.loads(SETTINGS.read_text(encoding="utf-8"))
    if PROFILES.exists():
        defaults.update(json.loads(PROFILES.read_text(encoding="utf-8")))
    return defaults


def save_settings(key, config):
    current = json.loads(PROFILES.read_text(encoding="utf-8")) if PROFILES.exists() else {}
    current[key] = config.json()
    tmp = PROFILES.with_suffix(".tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(PROFILES)


def progress(message):
    with LOCK:
        STATE["message"] = message


def archive_sources(paths, warnings):
    archived = []
    for path in paths:
        try:
            archived.append(LOT_DB.import_file(path, progress))
        except (OSError, ValueError, sqlite3.Error) as exc:
            warnings.append(f"ASC database · {Path(path).name} · {exc}")
    return archived


def measurement_paths(data):
    supplied = data.get("paths") or [data.get("path")]
    if not isinstance(supplied, list) or not all(isinstance(path, str) and path for path in supplied):
        raise ValueError("Select one or more ASC files.")
    return list(dict.fromkeys(Path(path).resolve() for path in supplied))


def measurement_outputs(data, output, warnings):
    flows = LOT_DB.test_flows()
    fallback = flows.get("") or get_settings()["measurement"]
    if "rows" in data:
        fallback = data
    groups = defaultdict(list)
    paths = measurement_paths(data)
    archived = archive_sources(paths, warnings)
    for path in paths:
        try:
            source = identity(path)
        except (OSError, ValueError):
            continue  # Already listed by the archive diagnostics.
        groups[lot_key(source.lot), source.version].append(source)
    for (key, version), sources in groups.items():
        profile = fallback if version == "Unknown" else flows.get(version)
        if profile is None:
            warnings.append(f"{key} · Ver.{version} · Save this test flow before generating its measurement report.")
            continue
        config = MeasurementConfig.create(profile["rows"], profile.get("wafer_order", ()))
        folder = LOT_DB.output_folder(key, "measurement")
        folder.mkdir(parents=True, exist_ok=True)
        try:
            path, _ = run_measurement([str(source.path) for source in sources], folder, config, progress,
                                      include_plots=bool(data.get("include_plots")), version=version)
            LOT_DB.register_output(key, "measurement", path, (source.wafer for source in sources), version)
            output.append(str(path))
        except (OSError, ValueError, sqlite3.Error) as exc:
            warnings.append(f"{key} · {version} · {exc}")
    progress(f"Archived {len(archived)} ASC file(s) · Saved {len(output)} measurement report(s).")
    return archived


def report_version(wafer):
    versions = {phase.source.version for phase in wafer.phases}
    return next(iter(versions)) if len(versions) == 1 else None


def run_job(action, data):
    warnings, output = [], []
    wafer = None
    try:
        if action == "lot-compact":
            before, after = LOT_DB.compact(progress)
            progress(f"Database compacted · {before / 1024**2:,.1f} MiB → {after / 1024**2:,.1f} MiB.")
        elif action in ("lot-import", "measurement"):
            if action == "measurement":
                archived = measurement_outputs(data, output, warnings)
            else:
                archived = archive_sources(measurement_paths(data), warnings)
                progress(f"Archived {len(archived)} ASC file(s) in Lot_Data.")
            with LOCK:
                STATE["lot_import"] = archived[0] if archived else None
        elif action == "reopen":
            wafer, warnings = read_existing(Path(data["path"]), progress)
            progress("Rechecking Excel Address and FBC data")
            wafer.map_stats
        elif action == "pattern-export":
            wafer = data["wafer"]
            source = wafer.phases[0].source
            folder = LOT_DB.output_folder(source.lot, "pattern")
            wt = wafer.wt_numbers.index(int(data["wt"]))
            chip = tuple(map(int, data["chip"]))
            blk = int(data["blk"])
            pattern = data["pattern"]
            if wafer.source_mode == "address" or chip not in wafer.chips or not 0 <= blk < 256:
                raise ValueError("Select a Chip and BLK with FBC data.")
            if pattern not in wafer.config.patterns:
                raise ValueError("Select an available Pattern.")
            progress(f"Exporting WT{wafer.wt_numbers[wt]} BLK {blk} · {pattern}")
            for path in save_pattern_report(wafer, folder, wt, chip, blk, pattern, data["kind"]):
                LOT_DB.register_output(source.lot, "pattern", path, (source.wafer,), report_version(wafer))
                output.append(str(path))
        elif action == "export":
            wafer = data["wafer"]
            source = wafer.phases[0].source
            kind = data.get("kind", "full")
            if kind not in {"full", "address", "fbc", "cat", "ppt", "monitor"}:
                raise ValueError("Unsupported export format.")
            if (wafer.source_mode != "full" and kind not in (wafer.source_mode, "cat")
                    or kind == "ppt" and not wafer.full):
                raise ValueError("Complete the full analysis or import the corresponding data first.")
            progress(f"Exporting {kind.upper()} report")
            selected = data.get("chip")
            chip = tuple(map(int, selected)) if kind == "full" and selected else None
            if chip is not None and chip not in wafer.chips:
                raise ValueError("The selected Chip is not in the current wafer.")
            folder = LOT_DB.output_folder(source.lot, kind)
            path = save_report(wafer, folder, kind, chip=chip,
                               monitor_chips=correlation_chips(data.get("chips"), wafer) if kind == "monitor" else None)
            LOT_DB.register_output(source.lot, kind, path, (source.wafer,), report_version(wafer))
            output.append(str(path))
        else:
            full = action == "analyze"
            config = Config.create(data["rows"], data.get("mode", "FBC0"), full=full, tail_bits=data.get("tail_bits"))
            paths = list(dict.fromkeys(Path(p).resolve() for p in data["paths"]))
            if not paths:
                raise ValueError("Select ASC files first.")
            groups = defaultdict(list)
            for path in paths:
                try:
                    source = identity(path)
                    groups[source.key].append(source)
                except ValueError as exc:
                    if full:
                        raise
                    warnings.append(str(exc))
            if full and len(groups) != 1:
                raise ValueError("Full analysis requires the same Lot/Wafer. Use batch export for multiple wafers.")
            for group in groups.values():
                try:
                    source_mode = data.get("source_mode", "full") if full else "full"
                    if source_mode not in ("full", "address", "fbc"):
                        raise ValueError("Invalid import mode.")
                    wafer = load_wafer(group, config, full=full, source_mode=source_mode, report=progress)
                    for row in wafer.manifest:
                        if row["missing"]:
                            warnings.append(f"{Path(row['path']).name} is missing TNO " + ", ".join(map(str, row["missing"])))
                        warnings.extend(f"{Path(row['path']).name} · {issue}" for issue in row["issues"])
                    archive_sources((source.path for source in group), warnings)
                    if not full:
                        if any(phase.fbc_error for phase in wafer.phases):
                            raise ValueError("Invalid FBC format. Check the file diagnostics.")
                        source = group[0]
                        folder = LOT_DB.output_folder(source.lot, "batch")
                        progress(f"Exporting {wafer.label}")
                        path = save_report(wafer, folder, "batch", batch_name(wafer))
                        LOT_DB.register_output(source.lot, "batch", path, (source.wafer,), report_version(wafer))
                        output.append(str(path))
                    elif source_mode == "full":
                        progress("Computing Wafer Maps, Address audit and Chip Vmin")
                        wafer.map_stats
                        wafer.all_vmin
                    elif source_mode == "fbc":
                        progress("Computing FBC Wafer Maps and Chip Vmin")
                        wafer.all_vmin
                except (OSError, ValueError) as exc:
                    if full:
                        raise
                    warnings.append(f"{group[0].label} · {exc}")
                    wafer = None
            if not full and not output:
                raise ValueError("No wafer was successfully exported in this batch.")
        with LOCK:
            if action == "measurement" and output:
                STATE["measurement_reports"] = output[:]
            STATE.update(working=False, message=STATE["message"] if action in ("measurement", "lot-import", "lot-compact") else "Completed",
                         output=output, warnings=warnings, error="")
            if action in ("analyze", "reopen"):
                STATE["wafer"] = wafer
    except Exception as exc:
        with LOCK:
            if action == "measurement" and output:
                STATE["measurement_reports"] = output[:]
            STATE.update(working=False, error=str(exc), output=output, warnings=warnings, message="Stopped")
        if not isinstance(exc, (OSError, ValueError)):
            import traceback
            traceback.print_exc()


def settings_import(path):
    return {"rows": csv_config(path), "mode": "FBC0"} if path.suffix.lower() == ".csv" else workbook_config(path)


def correlation_chips(raw, wafer):
    if raw is None:
        return None
    value = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, list) or any(not isinstance(xy, list) or len(xy) != 2
            or any(type(v) is not int for v in xy) for xy in value):
        raise ValueError("Chip selection must be a list of integer X/Y pairs.")
    chips = list(dict.fromkeys(tuple(xy) for xy in value))
    if not set(chips).issubset(wafer.chips):
        raise ValueError("The selected Chip is not in the current wafer.")
    return chips


def view(wafer, query):
    get = query.get
    number = int(get("wt", wafer.wt_numbers[0]))
    if number not in wafer.wt_numbers:
        raise ValueError(f"No data imported for WT{number}.")
    wt = wafer.wt_numbers.index(number)
    kind = get("view", "map")
    pattern = get("pattern", next(iter(wafer.config.patterns), ""))
    if kind == "map":
        layer = get("layer", "fail")
        if (layer not in MAPS and layer not in ("vmin_pattern", "vmin_merge")) or (layer in ("fail", "wr", "loss", "vmin_pattern") and pattern not in wafer.config.patterns):
            raise ValueError("Invalid Map type or Pattern.")
        return wafer.map(wt, pattern, layer)
    chip = None
    if "x" in query and "y" in query:
        chip = int(get("x")), int(get("y"))
        if chip not in wafer.chips:
            raise ValueError("Chip coordinates do not exist.")
    if kind == "grid" and chip is not None:
        return wafer.grid(chip)
    if kind in ("vmin_distribution", "monitor_correlation"):
        scope = get("scope", "chip")
        patterns = wafer.config.patterns
        merge_available = {"scan", "march"} <= {name.casefold() for name in patterns}
        if not (scope == "chip" or (scope == "merge" and merge_available)
                or (scope.startswith("pattern:") and scope.removeprefix("pattern:") in patterns)):
            raise ValueError("Invalid Vmin scope.")
        if kind == "monitor_correlation":
            if scope not in wafer.monitor_scopes:
                raise ValueError("Select Scan, March or Scan & March.")
            return wafer.monitor_correlation(wt, scope, chips=correlation_chips(get("chips"), wafer))
        if chip is None:
            raise ValueError("Select a Chip first.")
        return wafer.vmin_distribution(wt, chip, scope, with_matches=get("matches") == "1")
    if kind == "detail" and chip is not None:
        blk = int(get("blk"))
        if not 0 <= blk < 256:
            raise ValueError("BLK must be between 0 and 255.")
        detail = wafer.detail(wt, chip, blk)
        detail["addresses"] = []
        detail["wr_matches"] = {"labels": MATCH_LABELS, "patterns": {}}
        detail["voltage_comparisons"] = []
        covered_patterns = set()
        for name, scope in wafer.config.patterns.items():
            if name not in covered_patterns:
                comparison = fbc_voltage_comparison(detail["sweep"], name)
                detail["voltage_comparisons"].append(comparison)
                covered_patterns.update(comparison["patterns"])
            matches = list(wafer.pattern_matches(wt, chip, blk, scope))
            detail["addresses"].extend(row | {"pattern": name} for row in matches)
            detail["wr_matches"]["patterns"][name] = match_counts_by_voltage(scope, matches)
        return detail
    if kind == "audit":
        headers = list(AUDIT_COLUMNS.values())
        source = ([row[k] for k in AUDIT_COLUMNS] for row in wafer.audit()
                  if row["wt"] == number and (not pattern or row["pattern"] == pattern)
                  and (chip is None or (row["x"], row["y"]) == chip))
    elif kind == "address":
        headers = ["X", "Y", "BLK", "WL", "BL", "IO", "Cat.", *test_headers(wafer)]
        source = ((*row[:7], *(1 if test.tno in flags else None for flags in row[7] for test in wafer.config.tests))
                  for row in wafer.address_rows(chip))
    elif kind == "fbc":
        headers = ["X", "Y", "BLK", *test_headers(wafer, True)]
        order = compare_order(wafer)
        source = ((*row[:3], *(row[i] for i in order)) for row in wafer.fbc_rows(chip))
    elif kind == "vmin":
        headers = ["X", "Y", *VMIN_COLUMNS.values()]
        source = ((*xy, *(f"≥ {voltage_text(result[k])}" if k == "voltage" and result.get("relation") == ">=" else result[k] for k in VMIN_COLUMNS)) for (p, xy), result in wafer.all_vmin.items()
                  if p == wt and (chip is None or chip == xy))
    else:
        raise ValueError("View does not exist.")
    page = max(0, int(get("page", "0")))
    highlighted = None
    if kind == "address" and get("target") and chip is not None:
        target = tuple(int(n) for n in get("target").split(","))
        source_row = next((i for i, row in enumerate(wafer.address_rows(chip)) if row[2:6] == target), None)
        if source_row is None:
            raise ValueError("No matching Fail Address row found.")
        page, highlighted = divmod(source_row, 100)
    rows = list(islice(source, page * 100, page * 100 + 101))
    return {"headers": headers, "rows": rows[:100], "more": len(rows) > 100,
            "page": page, "highlighted": highlighted}


def chart_image_bytes(data):
    kind = data.get("format")
    content = data.get("content")
    if kind not in ("svg", "png") or not isinstance(content, str) or len(content) > 48 * 1024 * 1024:
        raise ValueError("Invalid chart image format or size.")
    if kind == "svg":
        payload = content.encode("utf-8")
        try:
            if "<!DOCTYPE" in content.upper() or "<!ENTITY" in content.upper():
                raise ValueError("Unsupported SVG document.")
            root = ElementTree.fromstring(payload)
            if root.tag != "{http://www.w3.org/2000/svg}svg":
                raise ValueError("Invalid SVG image.")
        except ElementTree.ParseError as exc:
            raise ValueError("Invalid SVG image.") from exc
    else:
        try:
            payload = base64.b64decode(content, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Invalid PNG image.") from exc
        if not payload.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Invalid PNG image.")
    if len(payload) > 32 * 1024 * 1024:
        raise ValueError("Chart image exceeds 32 MiB.")
    return payload


class DesktopAPI:
    def __init__(self):
        self._window = None

    def request(self, action, data):
        """Dispatch operations from the desktop page over the native JS bridge."""
        try:
            if action == "status":
                with LOCK:
                    result = {k: v for k, v in STATE.items() if k != "wafer"}
                    wafer = STATE["wafer"]
                    result["data"] = None if wafer is None else {
                        "label": wafer.label, "chips": len(wafer.chips), "phases": len(wafer.phases),
                        "wt_numbers": wafer.wt_numbers,
                        "patterns": list(wafer.config.patterns), "mode": wafer.config.mode,
                        "tail_bits": wafer.config.json()["tail_bits"],
                        "monitor_scopes": wafer.monitor_scopes,
                        "source_mode": wafer.source_mode, "manifest": wafer.manifest}
                return result
            if action == "settings":
                with LOCK:
                    return {"settings": get_settings(), "modes": MODES}
            if action == "view":
                with LOCK:
                    wafer = STATE["wafer"]
                    if wafer is None:
                        raise ValueError("Run analysis first.")
                    return view(wafer, data)
            if action == "save-chart":
                return self._save_chart(data)
            if action == "pick":
                return self._pick(data["kind"])
            if action == "lot-catalog":
                return LOT_DB.catalog(data.get("lot"), key=data.get("key"), keys=data.get("keys"),
                                      details_only=bool(data.get("details_only")))
            if action == "lot-distribution":
                return LOT_DB.analyze(data)
            if action == "lot-folder":
                LOT_DB.folder.mkdir(parents=True, exist_ok=True)
                os.startfile(LOT_DB.folder)
                return {"opened": True}
            if action == "lot-output-open":
                os.startfile(LOT_DB.output_file(data["id"]))
                return {"opened": True}
            if action == "lot-export-source":
                return self._export_asc(data["id"])
            if action == "measurement-paste":
                return paste_config(data["text"])
            if action == "test-flow-list":
                flows = LOT_DB.test_flows()
                with LOCK:
                    default = flows.get("") or get_settings()["measurement"]
                return {"flows": flows, "default": default}
            if action == "test-flow-save":
                config = MeasurementConfig.create(data["rows"], data.get("wafer_order", ()))
                with LOCK:
                    version = LOT_DB.save_test_flow(data["version"], config)
                return {"version": version, "config": config.json()}
            if action == "measurement-open":
                path = Path(data["path"])
                with LOCK:
                    current = STATE.get("measurement_reports", [])
                if str(path) not in current or not path.is_file():
                    raise ValueError("Generate a measurement report first.")
                os.startfile(path)
                return {"opened": True}
            if action == "measurement-demo":
                return {"paths": [str(MEASUREMENT_DEMO / name) for name in ("01.asc", "01_step30.asc", "25.asc", "lotB.asc")]}
            if action == "demo":
                return {"paths": [str(DEMO / f"SIM128_WT{i}.asc") for i in range(1, 4)],
                        "config": {"mode": data.get("mode", "FBC0"),
                                   "rows": csv_config(DEMO / "Config_TNO.csv")}}
            if action == "save-settings":
                key = data["profile"]
                if key not in ("full", "batch"):
                    raise ValueError("Invalid configuration type.")
                config = Config.create(data["rows"], data["mode"], full=key == "full", tail_bits=data.get("tail_bits"))
                with LOCK:
                    save_settings(key, config)
                return config.json()
            if action not in ("analyze", "batch", "export", "reopen", "pattern-export", "measurement", "lot-import", "lot-compact"):
                raise ValueError("Unknown operation.")
            with LOCK:
                if STATE["working"]:
                    raise ValueError("The previous job is still running.")
                if action in ("export", "pattern-export"):
                    data["wafer"] = STATE["wafer"]
                    if data["wafer"] is None:
                        raise ValueError("Run analysis first.")
                STATE.update(working=True, job=action, message="Preparing data", error="", output=[], warnings=[],
                             lot_import=None)
            Thread(target=run_job, args=(action, data), daemon=True).start()
            return {"started": True}
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            return {"bridge_error": str(exc)}

    def _export_asc(self, file_id):
        source = LOT_DB.original_source(file_id)
        lot, wafer, step = (source[key] for key in ("lot", "wafer", "step"))
        folder = LOT_DB.output_folder(lot, "original")
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{lot_key(lot)}#{wafer:02}_STEP{step}_{Path(source['filename']).stem}"
        path = output_path(folder, stem[:150], "asc")
        LOT_DB.export_original(file_id, path)
        LOT_DB.register_output(lot, "original", path, (wafer,), source["version"])
        return {"path": str(path), "cancelled": False}

    def _save_chart(self, data):
        payload = chart_image_bytes(data)
        format_name = data["format"]
        stem = Path(str(data.get("filename") or "Chart")).stem[:150]
        scopes = data.get("lot_scopes")
        if scopes is None and data.get("lot_key"):
            scopes = [data]
        if scopes:
            targets = []
            library = LOT_DB.catalog(keys=[scope["lot_key"] for scope in scopes], details_only=True)
            available = defaultdict(set)
            for row in library["sources"]:
                available[lot_key(row["lot"]), row["version"]].add(row["wafer"])
            for scope in scopes:
                lot = lot_key(scope["lot_key"])
                version = scope["version"]
                wafers = set(map(int, scope["wafers"]))
                if not wafers or not wafers.issubset(available[lot, version]):
                    raise ValueError("Select wafers from the Lot database first.")
                targets.append((lot, "lot-chart", wafers, version))
        else:
            with LOCK:
                analysis = STATE["wafer"]
            if analysis is None:
                raise ValueError("Run analysis before exporting a chart.")
            source = analysis.phases[0].source
            targets = [(source.lot, "chart", (source.wafer,), report_version(analysis))]
        written = []
        try:
            for lot, kind, wafers, version in targets:
                folder = LOT_DB.output_folder(lot, kind)
                folder.mkdir(parents=True, exist_ok=True)
                draft = None
                try:
                    with NamedTemporaryFile(dir=folder, prefix=".sram-chart-", delete=False) as stream:
                        draft = Path(stream.name)
                        stream.write(payload)
                    with LOCK:
                        path = output_path(folder, stem, format_name)
                        draft.replace(path)
                    written.append((lot, kind, path, wafers, version))
                finally:
                    if draft is not None:
                        draft.unlink(missing_ok=True)
            LOT_DB.register_outputs(written)
        except Exception:
            for _, _, path, _, _ in written:
                path.unlink(missing_ok=True)
            raise
        paths = [str(row[2]) for row in written]
        return {"path": paths[0], "paths": paths, "cancelled": False}

    def _pick(self, kind):
        from webview import FileDialog

        if kind in ("asc", "lot-asc"):
            paths = self._window.create_file_dialog(FileDialog.OPEN, allow_multiple=True,
                                                    file_types=("ASC Raw Data (*.asc)",))
        elif kind in ("settings", "report"):
            types = ("Excel / CSV (*.xlsx;*.xlsm;*.csv)",) if kind == "settings" else ("Excel (*.xlsx;*.xlsm)",)
            paths = self._window.create_file_dialog(FileDialog.OPEN, file_types=types)
        else:
            raise ValueError("Unsupported file picker type.")
        paths = list(paths or ())
        return {"paths": paths, "config": settings_import(Path(paths[0])) if kind == "settings" and paths else None}


def desktop_html():
    assets = HERE / "web"
    page = (assets / "index.html").read_text(encoding="utf-8")
    style = (assets / "style.css").read_text(encoding="utf-8")
    script = "\n".join((assets / name).read_text(encoding="utf-8") for name in ("app.js", "lot.js"))
    return page.replace("<!-- APP_STYLE -->", f"<style>{style}</style>").replace(
        "<!-- APP_SCRIPT -->", f"<script>{script}</script>")


def main():
    import webview

    api = DesktopAPI()
    api._window = webview.create_window("SRAM Wafer Studio", html=desktop_html(), js_api=api,
                                        width=1440, height=900, min_size=(760, 600), maximized=True)
    webview.start(gui="edgechromium", http_server=False)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        if "--desktop-launch" not in sys.argv and sys.stderr is not None:
            raise
        from ctypes import windll

        windll.user32.MessageBoxW(0, f"Unable to start SRAM Wafer Studio. Check that Microsoft Edge WebView2 Runtime is installed.\n\n{error}",
                                  "SRAM Wafer Studio", 0x10)
        raise SystemExit(1)
