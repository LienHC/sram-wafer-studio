"""Native ASC measurement parser and per-LOT report data."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
import csv
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from io import StringIO
from math import isfinite
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from engine import filename_wt, text_stream


KINDS = ("CURRENT", "FBC", "VMIN")
OVER_RANGE = "CURRENT_OVER_RANGE"
NUMBER = r"[-+]?[0-9]*\.?[0-9]+(?:[Ee][-+]?[0-9]+)?"
DELIMITER = r"(?=[\s,;\]]|$)"
SECTION = re.compile(r"^\s*TNO\s*=\s*(\d+)(?:[\s,;]|$)", re.I)
SECTION_START = re.compile(r"^\s*TNO\s*=", re.I)
FIELDS = re.compile(r"\b(LOTID|LOT|WNO|STEP|TNO|X|Y|CATLST)\s*[:=]\s*([^\s,;\]]+)", re.I)
MEASUREMENT = re.compile(r"\b(CURRENT|FCNTD|VMIN)\s*[:=]\s*", re.I)
CURRENT = re.compile(rf"^({NUMBER})\s*(MA|UA|A){DELIMITER}", re.I)
VOLTAGE = re.compile(rf"^({NUMBER})(?:\s*(MV|UV|V))?{DELIMITER}", re.I)
COUNT = re.compile(rf"^(\d+){DELIMITER}")
SYMBOL = r"([*#?/\-]+)"
UNAVAILABLE = {
    "CURRENT": re.compile(rf"^{SYMBOL}(?:\s*(?:MA|UA|A))?{DELIMITER}", re.I),
    "VMIN": re.compile(rf"^{SYMBOL}(?:\s*(?:MV|UV|V))?{DELIMITER}", re.I),
    "FBC": re.compile(rf"^{SYMBOL}{DELIMITER}"),
}


def _tno(value):
    value = str(value).strip()
    if not re.fullmatch(r"\d+(?:\.0+)?", value):
        raise ValueError("TNO must be a whole number.")
    number = int(value.split(".")[0])
    if number > 2147483647:
        raise ValueError("TNO exceeds the supported integer range.")
    return number


@dataclass(frozen=True)
class MeasurementConfig:
    items: dict
    wafer_order: tuple

    @classmethod
    def create(cls, rows, wafer_order=()):
        if not isinstance(rows, list):
            raise ValueError("TNO settings must be provided as rows.")
        items = {}
        for position, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                raise ValueError(f"Row {position}: expected TNO settings.")
            raw_tno, unit, name = (str(row.get(key, "") or "").strip() for key in ("tno", "unit", "name"))
            if row.get("tno") == 0:
                raw_tno = "0"
            if not (raw_tno or unit or name):
                continue
            if not raw_tno:
                raise ValueError(f"Row {position}: enter a TNO.")
            try:
                number = _tno(raw_tno)
            except ValueError as exc:
                raise ValueError(f"Row {position}: {exc}") from exc
            unit = unit.upper().replace("Μ", "U")
            if unit not in ("", "UA", "MA"):
                raise ValueError(f"Row {position}: current unit must be mA, uA or blank.")
            prior_unit, prior_name = items.get(number, ("", ""))
            if prior_unit and unit and prior_unit != unit:
                raise ValueError(f"TNO {number}: duplicate rows have conflicting current units.")
            items[number] = prior_unit or unit, prior_name or name
        if not items:
            raise ValueError("Enter at least one measurement TNO.")
        if isinstance(wafer_order, str):
            wafer_order = re.split(r"[\s,;]+", wafer_order.strip())
        order = []
        for number in wafer_order:
            text = str(number).strip().removeprefix("#")
            if not text:
                continue
            if not text.isdecimal() or not 1 <= int(text) <= 25 or int(text) in order:
                raise ValueError("Wafer order must contain unique wafer numbers #01 through #25.")
            order.append(int(text))
        return cls(items, tuple(order))

    def json(self):
        return {
            "rows": [{"tno": number, "unit": {"UA": "uA", "MA": "mA", "": ""}[unit], "name": name}
                     for number, (unit, name) in self.items.items()],
            "wafer_order": list(self.wafer_order),
        }

    def unit(self, number, kind):
        if kind == "CURRENT":
            return "mA" if self.items[number][0] == "MA" else "uA"
        return "V" if kind == "VMIN" else ""


def paste_config(text):
    if not isinstance(text, str) or len(text) > 1024 * 1024:
        raise ValueError("Paste up to 1 MiB of Excel cells.")
    try:
        table = csv.reader(StringIO(text.lstrip("\ufeff"), newline=""), dialect="excel-tab", strict=True)
        rows, order = [], []
        for cells in table:
            if not any(value.strip() for value in cells):
                continue
            if not rows and cells[0].strip().casefold() in ("tno", "test number"):
                continue
            if any(c.strip() for c in cells[4:]):
                raise ValueError(f"Pasted line {table.line_num}: expected TNO, Unit, Item Name and optional Map order.")
            tno, unit, name, wafer = (cells + [""] * 4)[:4]
            if tno.strip() or unit.strip() or name.strip():
                rows.append({"tno": tno, "unit": unit, "name": name})
            if wafer.strip():
                order.append(wafer)
    except csv.Error as exc:
        raise ValueError(f"Could not read the pasted Excel cells: {exc}") from exc
    return MeasurementConfig.create(rows, order).json()


@dataclass
class Source:
    path: Path
    lot: str = ""
    wafer: int = 0
    step: str = ""
    rank: int = 0
    wt: int = 0
    categories: dict = field(default_factory=dict)
    found: set = field(default_factory=set)

    @property
    def lot_key(self):
        return self.lot[:6]


def _parse_value(kind, tail, unit):
    if kind == "CURRENT" and (match := CURRENT.match(tail)):
        number = Decimal(match[1])
        source_scale = {"A": 0, "MA": -3, "UA": -6}[match[2].upper()]
        return float(number.scaleb(source_scale + (3 if unit == "mA" else 6)))
    if kind == "FBC" and (match := COUNT.match(tail)):
        return int(match[1])
    if kind == "VMIN" and (match := VOLTAGE.match(tail)):
        scale = {"V": 0, "MV": -3, "UV": -6}[(match[2] or "V").upper()]
        return float(Decimal(match[1]).scaleb(scale))
    if match := UNAVAILABLE[kind].match(tail):
        return OVER_RANGE if kind == "CURRENT" and re.fullmatch(r"\*{2,}", match[1]) else "-"
    raise ValueError(f"Invalid {kind} value or unit.")


def _record_header(source, values):
    lot = values.get("LOTID") or values.get("LOT")
    if lot:
        if source.lot and source.lot != lot:
            raise ValueError("LOT changes within file.")
        source.lot = lot
    if wafer := values.get("WNO"):
        if not wafer.isdecimal() or not 1 <= int(wafer) <= 25 or source.wafer not in (0, int(wafer)):
            raise ValueError("Invalid or inconsistent WNO.")
        source.wafer = int(wafer)
    if step := values.get("STEP"):
        if source.step and step != source.step:
            raise ValueError("STEP changes within file.")
        source.step = step


def read_source(source, file_id, config, db, progress, file_label, *, sink=None):
    """Stream ASC lines and spool full records to disk in bounded batches."""
    if sink is None:
        def sink(rows):
            db.executemany("INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?)", rows)

    number = None
    x = y = ""
    batch = []
    try:
        with text_stream(source.path) as stream:
            for line_no, raw in enumerate(stream, 1):
                raw = raw.rstrip("\r\n")
                try:
                    if header := SECTION.match(raw):
                        number = int(header[1])
                        x = y = ""
                        line = raw[header.end():]
                    elif SECTION_START.match(raw):
                        raise ValueError("Malformed section TNO.")
                    else:
                        line = raw
                    values = {match[1].upper(): match[2] for match in FIELDS.finditer(line)}
                    _record_header(source, values)
                    if number == 1000 and (bits := values.get("CATLST")):
                        x, y = values.get("X", x), values.get("Y", y)
                        if not re.fullmatch(r"[01]+", bits):
                            raise ValueError("Invalid CATLST.")
                        xy = int(x), int(y)
                        category = bits.find("1") + 1
                        if category:
                            if source.categories.setdefault(xy, category) != category:
                                raise ValueError(f"Conflicting CATLST for chip {xy}.")
                        continue
                    if number is None or (config is not None and number not in config.items):
                        continue
                    if "TNO" in values and int(values["TNO"]) != number:
                        raise ValueError(f"Record TNO differs from section {number}.")
                    x, y = values.get("X", x), values.get("Y", y)
                    for label in MEASUREMENT.finditer(line):
                        kind = label[1].upper().replace("FCNTD", "FBC")
                        unit = config.unit(number, kind) if config is not None else {
                            "CURRENT": "uA", "VMIN": "V", "FBC": "",
                        }[kind]
                        value = _parse_value(kind, line[label.end():], unit)
                        if isinstance(value, int) and value >= 2**63 or isinstance(value, float) and not isfinite(value):
                            raise ValueError(f"{kind} value is outside the supported range.")
                        xy = int(x), int(y)
                        batch.append((file_id, line_no, number, *xy, kind, value, unit, raw))
                        source.found.add(number)
                    if len(batch) >= 2000:
                        sink(batch)
                        batch.clear()
                        progress(f"Reading ASC {file_label}: {line_no:,} lines · {source.path.name}")
                except (ValueError, ArithmeticError, OverflowError) as exc:
                    raise ValueError(f"{source.path}:{line_no} · TNO {number}: {exc}\n{raw[:350]}") from exc
    except OSError as exc:
        raise ValueError(f"Could not read {source.path}: {exc}") from exc
    if not (source.lot and source.wafer and source.step):
        raise ValueError(f"{source.path}: missing LOT/WNO/STEP.")
    step = re.fullmatch(r"[^\d]*(\d+)[^\d]*", source.step)
    if not step:
        raise ValueError(f"{source.path}: expected numeric STEP or a prefix plus number.")
    source.rank = int(step[1])
    if batch:
        sink(batch)


def assign_wt(sources):
    lots = defaultdict(lambda: defaultdict(list))
    for source in sources:
        lots[source.lot, source.wafer][source.rank].append(source)
    for (lot, wafer), stages in lots.items():
        if len(stages) > 3:
            raise ValueError(f"More than three distinct STEP values for LOT {lot}, wafer #{wafer:02}.")
        claims = {}
        for stage, members in sorted(stages.items()):
            labels = {label for item in members if (label := filename_wt(item.path)) is not None}
            if labels:
                if len(labels) > 1 or claims.keys() & labels:
                    raise ValueError(f"Conflicting WT labels for LOT {lot}, wafer #{wafer:02}.")
                claims[labels.pop()] = stage
        available = iter(wt for wt in range(1, 4) if wt not in claims)
        ranks = {stage: wt for wt, stage in claims.items()}
        for stage, members in sorted(stages.items()):
            if stage not in ranks:
                ranks[stage] = next(available)
            for source in members:
                source.wt = ranks[stage]


@dataclass
class LotData:
    sources: list
    records: sqlite3.Connection
    values: dict = field(default_factory=lambda: defaultdict(dict))
    coords: dict = field(default_factory=lambda: defaultdict(set))
    shape: dict = field(default_factory=lambda: defaultdict(set))
    categories: dict = field(default_factory=dict)

    def entries(self):
        for file_id, source in self.sources:
            for row in self.records.execute(
                "SELECT line,tno,x,y,kind,value,unit,raw FROM records WHERE file=? ORDER BY rowid", (file_id,),
            ):
                yield source, *row

    def collect(self):
        for source, line, tno, x, y, kind, value, _, _ in self.entries():
            chip = source.wafer, x, y
            series = source.wt, tno, kind
            if self.values[series].setdefault(chip, value) != value:
                raise ValueError(f"{source.path}:{line}: conflicting values for wafer #{source.wafer:02}, "
                                 f"chip ({x}, {y}), WT{source.wt}, TNO {tno} {kind}.")
            self.coords[source.wafer].add((x, y))
            self.shape[source.wafer].add((x, y))
        for _, source in self.sources:
            for xy, cat in source.categories.items():
                self.shape[source.wafer].add(xy)
                key = source.wafer, source.wt, *xy
                if self.categories.setdefault(key, cat) != cat:
                    raise ValueError(f"{source.path}: conflicting CATLST for WT{source.wt}, chip {xy}.")


def _publish(parent, stem, workbook):
    pattern = re.compile(rf"{re.escape(stem)}_v(\d+)(?:\.xlsx)?$", re.I)
    versions = [int(match[1]) for item in parent.iterdir() if (match := pattern.fullmatch(item.name))]
    version = max(versions, default=0) + 1
    while True:
        folder = parent / f"{stem}_v{version:03}"
        try:
            folder.mkdir()
            break
        except FileExistsError:
            version += 1
    output = folder / (folder.name + ".xlsx")
    try:
        workbook.replace(output)
    except OSError:
        folder.rmdir()
        raise
    return output


def report_title(lot, wafers, wts, version=None):
    ids = sorted(set(wafers))
    prefix = lot.strip()[:6].upper()
    wafer = f"#{ids[0]:02}" if len(ids) == 1 else f" · {len(ids)} wafers"
    stages = "-".join(f"WT{number}" for number in sorted(set(wts)))
    return " ".join(part for part in (prefix + wafer, stages,
                                      f"Ver.{version}" if version and version != "Unknown" else "") if part)


def run_measurement(paths, destination, config, progress, include_plots=False, version=None):
    from measurement_report import write_report

    if not isinstance(paths, list) or not paths or not all(isinstance(path, str) for path in paths):
        raise ValueError("Select at least one ASC file.")
    sources = [Source(path) for path in dict.fromkeys(Path(path).resolve() for path in paths)]
    for source in sources:
        if source.path.suffix.lower() != ".asc" or not source.path.is_file():
            raise ValueError(f"ASC file not found: {source.path}")
    parent = Path(destination).resolve() if destination else sources[0].path.parent
    if not parent.is_dir():
        raise ValueError("Select an existing measurement output folder.")
    with TemporaryDirectory(dir=parent, prefix=".sram-measurement-") as temporary:
        stage = Path(temporary)
        output = stage / "combined.xlsx"
        with closing(sqlite3.connect(stage / "asc.sqlite")) as db:
            db.execute("CREATE TABLE records(file,line,tno,x,y,kind,value,unit,raw)")
            for idx, source in enumerate(sources, 1):
                label = f"{idx}/{len(sources)}"
                progress(f"Reading ASC {label}: {source.path.name}")
                read_source(source, idx, config, db, progress, label)
            db.execute("CREATE INDEX records_by_file ON records(file)")
            count = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            assign_wt(sources)
            lots = {}
            for idx, source in enumerate(sources, 1):
                lots.setdefault(source.lot, LotData([], db)).sources.append((idx, source))
            pcs, skipped = write_report(output, lots, config, progress, include_plots, version=version)
        if pcs == 1:
            heading = report_title(sources[0].lot, (source.wafer for source in sources),
                                   (source.wt for source in sources), version)
            stem = f"{heading}_TNOdata_{date.today():%Y%m%d}"
        else:
            wt = "-".join(f"WT{number}" for number in sorted({source.wt for source in sources}))
            lot = sources[0].lot_key.upper()
            scope = f"_{len(lots)}lots" if len(lots) > 1 else ""
            test_ver = f"_Ver.{version}" if version and version != "Unknown" else ""
            stem = f"{lot}_{wt}{scope}{test_ver}_{pcs}pcs_TNOdata_{date.today():%Y%m%d}"
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)
        progress("Saving the combined measurement report")
        path = _publish(parent, stem, output)
    summary = f"1 report / {len(sources)} files / {count} source records / {skipped} skipped file-TNO pairs"
    return path, summary
