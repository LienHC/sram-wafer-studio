"""Portable, local ASC archive and indexed Lot measurement distributions."""
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from itertools import accumulate
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile, TemporaryDirectory
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3

from engine import BLKS, identity, read_asc
from measurement import MeasurementConfig, OVER_RANGE, Source, read_source


SCHEMA_VERSION = 3
APP_ID = 0x5352414D
CHUNK_SIZE = 1024 * 1024
VECTOR = Struct(f"<{BLKS}Q")
OUTPUTS = {
    "measurement": "Wafer_Measurement", "full": "Full_Analysis", "address": "Fail_Address",
    "fbc": "Fail_BLK", "cat": "Cat_Map", "ppt": "Wafer_Maps_PPT", "batch": "Batch_Export",
    "monitor": "WR_Correlation", "pattern": "Pattern_Details", "chart": "Charts",
    "lot-chart": "LOT_Charts", "original": "Raw_ASC",
}
UNITS = {"CURRENT": "µA", "FBC": "bits / die", "VMIN": "V", "FBC by BLK": "bits / BLK"}
SOURCE_SCHEMA = """CREATE TABLE sources (
    id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE, filename TEXT NOT NULL,
    lot TEXT NOT NULL, wafer INTEGER NOT NULL, step INTEGER NOT NULL, wt INTEGER,
    version TEXT NOT NULL, size INTEGER NOT NULL,
    UNIQUE (lot, wafer, step, version)
)"""
SCHEMA = """
CREATE TABLE originals (
    source INTEGER REFERENCES sources, part INTEGER, data BLOB NOT NULL,
    PRIMARY KEY (source, part)
) WITHOUT ROWID;
CREATE TABLE readings (
    source INTEGER REFERENCES sources, tno INTEGER, kind TEXT, x INTEGER, y INTEGER,
    line INTEGER NOT NULL, value, PRIMARY KEY (source, tno, kind, x, y)
) WITHOUT ROWID;
CREATE TABLE vectors (
    source INTEGER REFERENCES sources, tno INTEGER, x INTEGER, y INTEGER,
    line INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY (source, tno, x, y)
) WITHOUT ROWID;
CREATE TABLE series (
    source INTEGER REFERENCES sources, tno INTEGER, kind TEXT,
    PRIMARY KEY (source, tno, kind)
) WITHOUT ROWID;
"""


REPORT_SCHEMA = """CREATE TABLE reports (
    id INTEGER PRIMARY KEY, lot_key TEXT NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
    wafers TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, version TEXT
)"""


def lot_key(lot):
    key = lot.strip()[:6].upper()
    if not key:
        raise ValueError("A Lot ID is required.")
    return key


def lot_component(lot):
    leaf = re.sub(r"[^A-Z0-9_.-]", "_", lot_key(lot)).strip(".") or "_LOT"
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", leaf.split(".")[0]):
        leaf = "_" + leaf
    return leaf


class LotDatabase:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / "lot.sqlite3"

    @contextmanager
    def connection(self, *, write=False):
        if write:
            self.folder.mkdir(parents=True, exist_ok=True)
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            rebuild = write and db.execute("PRAGMA user_version").fetchone()[0] in (1, 2)
            db.execute("PRAGMA foreign_keys=" + ("OFF" if rebuild else "ON"))
            if write:
                db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            fresh = write and not (version or app_id) and not db.execute("SELECT 1 FROM sqlite_master").fetchone()
            if not fresh and (app_id != APP_ID or version not in (1, 2, SCHEMA_VERSION)):
                raise ValueError(f"This Studio cannot open the Lot database format version {version}. "
                                 "Keep the original data folder and use a compatible Studio version.")
            if fresh:
                db.execute(SOURCE_SCHEMA)
                for sql in SCHEMA.strip().split(";"):
                    if sql.strip():
                        db.execute(sql)
                db.execute(REPORT_SCHEMA)
                db.execute(f"PRAGMA application_id={APP_ID}")
            elif write and version < SCHEMA_VERSION:
                db.execute(SOURCE_SCHEMA.replace("sources (", "sources_v3 (", 1))
                db.execute("INSERT INTO sources_v3 SELECT * FROM sources")
                db.execute("DROP TABLE sources")
                db.execute("ALTER TABLE sources_v3 RENAME TO sources")
                if version == 1:
                    db.execute(REPORT_SCHEMA)
                else:
                    db.execute("ALTER TABLE reports ADD COLUMN version TEXT")
            if write and (fresh or rebuild):
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                db.commit()
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db

    def test_flows(self):
        folder = self.folder / "Test Flow"
        profiles = {}
        for path in sorted(folder.glob("*/TNO.json")):
            name = path.parent.name
            if name == "Default":
                version = ""
            elif re.fullmatch(r"Ver\.[A-Z]{2}", name):
                version = name[4:]
            else:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            profiles[version] = MeasurementConfig.create(data["rows"], data.get("wafer_order", ())).json()
        return profiles

    def save_test_flow(self, name, config):
        version = re.sub(r"^VER[.\s]*", "", name.strip().upper())
        if version and not re.fullmatch(r"[A-Z]{2}", version):
            raise ValueError("Enter a two-letter test version, for example Ver.EA.")
        folder = self.folder / "Test Flow" / (f"Ver.{version}" if version else "Default")
        folder.mkdir(parents=True, exist_ok=True)
        draft = None
        try:
            with NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8", delete=False) as stream:
                draft = Path(stream.name)
                json.dump(config.json(), stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            draft.replace(folder / "TNO.json")
        finally:
            if draft is not None:
                draft.unlink(missing_ok=True)
        return version

    def import_file(self, filename, progress):
        path = Path(filename)
        if path.suffix.lower() != ".asc" or not path.is_file():
            raise ValueError("Select an existing ASC file.")
        with TemporaryDirectory(prefix="studio-lot-") as stage:
            snapshot = Path(stage) / path.name
            digest = hashlib.sha256()
            size = 0
            progress(f"Reading ASC · {path.name}")
            with path.open("rb") as stream, snapshot.open("wb") as copy:
                starting = os.fstat(stream.fileno())
                while chunk := stream.read(CHUNK_SIZE):
                    digest.update(chunk)
                    copy.write(chunk)
                    size += len(chunk)
                    if size // CHUNK_SIZE % 32 == 0:
                        progress(f"Reading ASC · {size / 1024**2:.0f} MiB · {path.name}")
                finished = os.fstat(stream.fileno())
                if size != starting.st_size or (starting.st_size, starting.st_mtime_ns) != (finished.st_size, finished.st_mtime_ns):
                    raise ValueError(f"{path.name} changed while it was being read. Import it after the ASC is complete.")
            key = digest.hexdigest()
            meta = identity(snapshot)
            if not 1 <= meta.wafer <= 25:
                raise ValueError(f"{path.name}: WNO must be between 1 and 25.")
            with self.connection(write=True) as db:
                existing = db.execute("SELECT id,lot,version FROM sources WHERE sha256=?", (key,)).fetchone()
                if existing:
                    return {"lot": existing["lot"], "id": existing["id"], "version": existing["version"], "message": "ASC is already in the Lot database."}
                same_stage = db.execute("SELECT filename FROM sources WHERE lot=? AND wafer=? AND step=? AND version=?",
                                        (meta.lot, meta.wafer, meta.step, meta.version)).fetchone()
                if same_stage:
                    raise ValueError(f"Lot {meta.lot} / wafer #{meta.wafer:02} / STEP {meta.step} already has "
                                     f"{same_stage['filename']} for {meta.version}. Choose the existing source in the database.")
                file_id = db.execute(
                    "INSERT INTO sources(sha256,filename,lot,wafer,step,wt,version,size) VALUES(?,?,?,?,?,?,?,?)",
                    (key, path.name, meta.lot, meta.wafer, meta.step, meta.source_wt, meta.version, size),
                ).lastrowid
                count = self._collect(db, snapshot, meta, file_id, progress)
                progress(f"Archiving original ASC · {path.name}")
                with snapshot.open("rb") as source:
                    for index, chunk in enumerate(iter(lambda: source.read(CHUNK_SIZE), b"")):
                        db.execute("INSERT INTO originals VALUES (?,?,?)", (file_id, index, gzip.compress(chunk, 4, mtime=0)))
            return {"lot": meta.lot, "id": file_id, "version": meta.version,
                    "message": f"Saved {meta.lot}#{meta.wafer:02} · {count:,} measurement records or BLK vectors."}

    @staticmethod
    def _collect(db, snapshot, meta, file_id, progress):
        source = Source(snapshot)
        series = set()

        def save_readings(rows):
            for _, line, tno, x, y, kind, value, _, _ in rows:
                key = file_id, tno, kind, x, y
                cursor = db.execute("INSERT INTO readings VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                                    (*key, line, value))
                if not cursor.rowcount:
                    stored = db.execute("SELECT value FROM readings WHERE source=? AND tno=? AND kind=? AND x=? AND y=?",
                                        key).fetchone()[0]
                    if stored != value:
                        raise ValueError(f"{snapshot.name}:{line}: conflicting {kind} at TNO {tno}, X{x}, Y{y}.")
                series.add((tno, kind))

        def save_vector(chip, tno, line, values):
            packed = VECTOR.pack(*values)
            cursor = db.execute("INSERT INTO vectors VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                                (file_id, tno, *chip, line, packed))
            if not cursor.rowcount:
                stored = db.execute("SELECT data FROM vectors WHERE source=? AND tno=? AND x=? AND y=?",
                                    (file_id, tno, *chip)).fetchone()[0]
                if stored != packed:
                    raise ValueError(f"{snapshot.name}:{line}: conflicting FBC by BLK for TNO {tno}, chip {chip}.")
            series.add((tno, "FBC by BLK"))

        progress(f"Indexing CURRENT, FBC and Vmin · {snapshot.name}")
        read_source(source, file_id, None, db, progress, "1/1", sink=save_readings)
        phase = read_asc(meta, None, addresses=False, report=progress, fbc_sink=save_vector)
        if phase.fbc_error:
            raise ValueError(f"{snapshot.name}: " + " ".join(phase.issues[:3]))
        db.executemany("INSERT INTO series VALUES (?,?,?)", ((file_id, tno, kind) for tno, kind in series))
        return sum(db.execute(f"SELECT count(*) FROM {table} WHERE source=?", (file_id,)).fetchone()[0]
                   for table in ("readings", "vectors"))

    def output_folder(self, lot, kind):
        return self.folder / lot_component(lot) / OUTPUTS[kind]

    def register_output(self, lot, kind, path, wafers, version=None):
        path = Path(path).resolve()
        relative = path.relative_to(self.output_folder(lot, kind).resolve())
        if not relative.parts or not path.is_file():
            raise ValueError("The output file is unavailable.")
        stored = path.relative_to(self.folder.resolve()).as_posix()
        with self.connection(write=True) as db:
            db.execute("INSERT INTO reports(lot_key,kind,path,wafers,version) VALUES(?,?,?,?,?)",
                       (lot_key(lot), kind, stored, json.dumps(sorted(set(wafers))), version))

    def output_file(self, file_id):
        with self.connection() as db:
            row = db.execute("SELECT path FROM reports WHERE id=?", (int(file_id),)).fetchone()
        if row is None:
            raise ValueError("Choose a saved output file.")
        path = (self.folder / row["path"]).resolve()
        if not path.is_relative_to(self.folder.resolve()) or not path.is_file():
            raise ValueError("This output is no longer at its saved location.")
        return path

    def catalog(self, lot=None, *, key=None):
        result = {"folder": str(self.folder), "lots": [], "sources": [], "series": [], "outputs": [], "versions": []}
        if not self.path.is_file():
            return result
        with self.connection() as db:
            lots = defaultdict(lambda: {"files": 0, "wafers": set(), "outputs": 0})
            for row in db.execute("SELECT lot, wafer, version, count(*) AS files FROM sources GROUP BY lot, wafer, version"):
                detail = lots[lot_key(row["lot"]), row["version"]]
                detail["files"] += row["files"]
                detail["wafers"].add(row["wafer"])
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            has_reports = schema >= 2
            version_col = "version" if schema >= 3 else "NULL AS version"
            result["versions"] = [row[0] for row in db.execute("SELECT DISTINCT version FROM sources ORDER BY version")]
            if has_reports:
                for row in db.execute(f"SELECT lot_key, wafers, {version_col} FROM reports"):
                    detail = lots[row["lot_key"], row["version"]]
                    detail["wafers"].update(json.loads(row["wafers"]))
                    detail["outputs"] += 1
            order = sorted(lots, key=lambda pair: (pair[0], pair[1] is None, pair[1] or ""))
            result["lots"] = [{"lot": prefix, "version": version, "files": lots[prefix, version]["files"],
                               "wafers": len(lots[prefix, version]["wafers"]), "outputs": lots[prefix, version]["outputs"]}
                              for prefix, version in order]
            if lot is not None or key is not None:
                where, value = ("substr(upper(lot),1,6)=?", lot_key(key)) if key is not None else ("lot=?", lot)
                result["sources"] = [dict(row) for row in db.execute(
                    "SELECT id,filename,lot,wafer,step,wt,version,size FROM sources WHERE " + where + " ORDER BY wafer,lot,step",
                    (value,)
                )]
                result["series"] = [dict(row) for row in db.execute(
                    "SELECT series.source, tno, kind FROM series JOIN sources ON sources.id=series.source WHERE "
                    + where + " ORDER BY tno,kind", (value,)
                )]
                label_source_wts(result["sources"])
                if has_reports:
                    result["outputs"] = [
                        {**dict(row), "wafers": json.loads(row["wafers"]), "name": Path(row["path"]).name,
                         "function": OUTPUTS[row["kind"]]}
                        for row in db.execute(f"SELECT id,kind,path,wafers,{version_col} FROM reports WHERE lot_key=? ORDER BY id DESC",
                                              (lot_key(key if key is not None else lot),))
                    ]
        return result

    def original_source(self, file_id):
        with self.connection() as db:
            row = db.execute("SELECT lot,wafer,step,filename,version FROM sources WHERE id=?", (int(file_id),)).fetchone()
            if row is None:
                raise ValueError("Choose an imported ASC source.")
            return dict(row)

    def export_original(self, file_id, path):
        draft = None
        try:
            with self.connection() as db:
                rows = db.execute("SELECT data FROM originals WHERE source=? ORDER BY part", (int(file_id),))
                with NamedTemporaryFile(dir=path.parent, prefix=".studio-asc-", delete=False) as stream:
                    draft = Path(stream.name)
                    for row in rows:
                        stream.write(gzip.decompress(row["data"]))
                draft.replace(path)
        finally:
            if draft is not None:
                draft.unlink(missing_ok=True)

    def analyze(self, query):
        key, tno, kind = query.get("key"), int(query["tno"]), query["kind"]
        if kind not in UNITS:
            raise ValueError("Choose a supported measurement.")
        wafer, step, blk = (int(query[key]) if query.get(key) not in ("", None) else None
                            for key in ("wafer", "step", "blk"))
        if kind == "FBC by BLK" and blk is not None and not 0 <= blk < BLKS:
            raise ValueError("Choose a BLK between 0 and 255.")
        table, column = ("vectors", "data") if kind == "FBC by BLK" else ("readings", "value")
        conditions = ["substr(upper(s.lot),1,6)=?" if key is not None else "s.lot=?", "d.tno=?"]
        params = [lot_key(key) if key is not None else query["lot"], tno]
        if query.get("wafers") is not None:
            if not isinstance(query["wafers"], list) or not query["wafers"]:
                return distributions({}, {}, kind)
            wafers = sorted({int(number) for number in query["wafers"]})
            if not all(1 <= number <= 25 for number in wafers):
                raise ValueError("Choose wafer IDs between 01 and 25.")
            conditions.append("s.wafer IN (" + ",".join("?" for _ in wafers) + ")")
            params.extend(wafers)
        for field, value in (("wafer", wafer), ("step", step), ("version", query.get("version") or None)):
            if value is not None:
                conditions.append(f"s.{field}=?")
                params.append(value)
        if table == "readings":
            conditions.append("d.kind=?")
            params.append(kind)
        filters = " AND ".join(conditions)
        with self.connection() as db:
            rows = db.execute(f"SELECT s.*, d.{column} AS observation FROM sources s "
                              f"JOIN {table} d ON d.source=s.id WHERE {filters}", params)
            groups, excluded = build_groups(rows, kind, blk)
        return distributions(groups, excluded, kind)


def label_source_wts(sources):
    """Fill in missing WT labels when archive STEP order is unambiguous."""
    groups = defaultdict(list)
    for row in sources:
        groups[row["lot"], row["wafer"], row["version"]].append(row)
    for group in groups.values():
        ordered = sorted(group, key=lambda row: row["step"])
        if len(ordered) <= 3 and all(row["wt"] in (None, i) for i, row in enumerate(ordered, 1)):
            for i, row in enumerate(ordered, 1):
                row["wt"] = i


def build_groups(rows, kind, blk):
    groups = {}
    excluded = Counter()
    for row in rows:
        label = f"#{row['wafer']:02} · STEP {row['step']}"
        if row["wt"] is not None:
            label = f"#{row['wafer']:02} · WT{row['wt']} · STEP {row['step']}"
        key = (row["lot"], row["wafer"], row["step"], label)
        group = groups.setdefault(key, Counter())
        value = row["observation"]
        if kind == "FBC by BLK":
            values = VECTOR.unpack(value)
            group.update(values if blk is None else (values[blk],))
        elif value == OVER_RANGE:
            excluded["Overrange"] += 1
        elif kind == "VMIN" and value == 99.99:
            excluded["Pass code"] += 1
        elif not isinstance(value, (int, float)) or kind == "VMIN" and value == -99.99:
            excluded["Unavailable"] += 1
        else:
            group[value] += 1
    return groups, excluded


def describe(counts):
    values = sorted(counts)
    ordered = list(accumulate(counts[value] for value in values))
    n = ordered[-1]

    def percentile(p):
        pos = (n - 1) * p
        lo, hi = math.floor(pos), math.ceil(pos)
        a, b = values[bisect_right(ordered, lo)], values[bisect_right(ordered, hi)]
        return a + (b - a) * (pos - lo)

    low, high = values[0], values[-1]
    q1, median, q3, p95 = (percentile(p) for p in (0.25, 0.5, 0.75, 0.95))
    mean = math.fsum(value * (counts[value] / n) for value in values)
    # hypot-style scaling avoids squaring a large numeric ASC value.
    spread = max(abs(low - mean), abs(high - mean))
    sd = spread * math.sqrt(math.fsum(((value - mean) / spread) ** 2 * (counts[value] / (n - 1))
                                      for value in values)) if n > 1 and spread else 0
    iqr = q3 - q1
    lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    inside = [value for value in values if lower <= value <= upper]
    outliers = [(value, counts[value]) for value in values if value < lower or value > upper]
    return {"n": n, "min": low, "max": high, "q1": q1, "median": median, "q3": q3, "p95": p95,
            "mean": mean, "sd": sd, "low": inside[0], "high": inside[-1],
            "outliers": sum(count for _, count in outliers), "markers_reduced": len(outliers) > 100,
            "markers": outliers if len(outliers) <= 100 else outliers[:50] + outliers[-50:]}


def histogram(counts, stats, kind):
    low, high, n = stats["min"], stats["max"], stats["n"]
    if kind != "CURRENT" and len(counts) <= 24:
        return {"bins": [{"x": value, "count": count} for value, count in sorted(counts.items())], "exact": True}
    if low == high:
        return {"bins": [{"x": low, "count": n}], "exact": True}
    span = high - low
    width = 2 * (stats["q3"] - stats["q1"]) / n ** (1 / 3)
    ideal = span / width if width else math.sqrt(n)
    size = max(5, min(40, math.ceil(min(40, ideal))))
    width = span / size
    frequencies = [0] * size
    for value, count in counts.items():
        frequencies[min(size - 1, int((value - low) / width))] += count
    bins = [{"left": low + i * width, "right": low + (i + 1) * width, "count": count}
            for i, count in enumerate(frequencies)]
    curve = []
    if kind == "CURRENT" and n >= 8 and len(counts) >= 4 and stats["sd"] > 0:
        for i in range(121):
            x = low + span * i / 120
            z = (x - stats["mean"]) / stats["sd"]
            expected = math.exp(-0.5 * (z * z)) / math.sqrt(2 * math.pi) * (width / stats["sd"]) * n
            curve.append((x, expected))
    return {"bins": bins, "exact": False, "curve": curve}


def distributions(groups, excluded, kind):
    pooled = Counter()
    boxes = []
    multiple_lots = len({lot for lot, _, _, _ in groups}) > 1
    for (lot, _, _, label), counts in sorted(groups.items(), key=lambda group: group[0][1:]):
        if multiple_lots:
            label = f"{lot} {label}"
        if counts:
            pooled.update(counts)
            boxes.append({"label": label, **describe(counts)})
    result = {"unit": UNITS[kind], "kind": kind, "excluded": dict(excluded), "groups": boxes}
    if not pooled:
        return result
    stats = describe(pooled)
    cumulative = 0
    ecdf = []
    ordered = sorted(pooled.items())
    # Keep the ECDF payload compact; retained points use their exact cumulative probability.
    stride = max(1, math.ceil(len(ordered) / 1400))
    for index, (value, count) in enumerate(ordered):
        cumulative += count
        if index % stride == 0 or index == len(ordered) - 1:
            ecdf.append((value, cumulative / stats["n"]))
    return {**result, "stats": stats, "histogram": histogram(pooled, stats, kind), "ecdf": ecdf,
            "ecdf_reduced": stride > 1}
