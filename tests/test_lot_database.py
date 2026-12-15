from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from lot_database import LotDatabase, VECTOR, raw_vector


def make_asc(path, data, *, lot="LOT900A", wafer=1, step=2):
    text = f"LOTID={lot} WNO={wafer:02} STEP=WTT{step}\nPROGRAM=SIM_VER_EA\n" + data
    path.write_bytes(text.encode("utf-8").replace(b"\n", b"\r\n"))
    return path


def query(db, tno, kind, **filters):
    return db.analyze({"lot": "LOT900A", "tno": tno, "kind": kind, **filters})


class LotDatabaseTests(TestCase):
    def test_portable_archive_and_deduplication(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            db = LotDatabase(root / "old" / "Lot_Data")
            original = make_asc(root / "sample_WT2.asc",
                                "TNO=500 X=1 Y=2 CURRENT=0.012 MA\nX=1 Y=2 CURRENT=12 UA\n")
            expected = original.read_bytes()
            result = db.import_file(original, lambda _: None)
            self.assertEqual(db.import_file(original, lambda _: None)["id"], result["id"])
            original.unlink()
            new_path = root / "new" / "Lot_Data"
            shutil.copytree(db.folder, new_path)
            copied = LotDatabase(new_path)
            self.assertEqual(copied.catalog("LOT900A")["sources"][0]["wt"], 2)
            self.assertEqual(copied.catalog("LOT900A")["sources"][0]["version"], "EA")
            self.assertEqual(query(copied, 500, "CURRENT")["stats"]["n"], 1)
            self.assertEqual(query(copied, 500, "CURRENT")["stats"]["median"], 12)
            saved = root / "restored.asc"
            copied.export_original(result["id"], saved)
            self.assertEqual(saved.read_bytes(), expected)

    def test_filters_normal_curve_and_stepwise_distributions(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            db = LotDatabase(root / "Lot_Data")
            records = "TNO=500\n"
            records += "".join(f"X={x} Y=2 CURRENT={value} UA\n" for x, value in enumerate(range(7, 17)))
            vector = [0] * 256
            vector[255] = 12
            blocks = "TNO=350 DUT=9 X=1 Y=2 FBC BY BLK= " + " ".join(map(str, vector[:128]))
            blocks += "\n" + " ".join(map(str, vector[128:])) + "\n"
            first = make_asc(root / "wafer01_WT1.asc", records + blocks + "TNO=502 X=1 Y=2 VMIN=99.99\n"
                             "X=2 Y=2 VMIN=580 mV\n")
            second = make_asc(root / "wafer02_WT2.asc", "TNO=500 X=1 Y=2 CURRENT=100 UA\n", wafer=2, step=3)
            db.import_file(first, lambda _: None)
            db.import_file(second, lambda _: None)
            current = query(db, 500, "CURRENT", wafer=1)
            self.assertEqual(current["stats"]["median"], 11.5)
            self.assertEqual(current["stats"]["n"], 10)
            self.assertEqual(current["stats"]["q1"], 9.25)
            self.assertAlmostEqual(current["stats"]["p95"], 15.55)
            self.assertTrue(current["histogram"]["curve"])
            self.assertEqual(current["ecdf"][-1], (16.0, 1.0))
            self.assertEqual(query(db, 500, "CURRENT", step=3)["stats"]["n"], 1)
            self.assertEqual(query(db, 500, "CURRENT")["stats"]["max"], 100)
            volts = query(db, 502, "VMIN")
            self.assertTrue(volts["histogram"]["exact"])
            self.assertEqual(volts["excluded"], {"Pass code": 1})
            self.assertEqual(volts["stats"]["min"], 0.58)
            self.assertEqual(query(db, 350, "FBC by BLK")["stats"]["n"], 256)
            self.assertEqual(query(db, 350, "FBC by BLK", blk=0)["stats"]["max"], 0)
            self.assertEqual(query(db, 350, "FBC by BLK", blk=255)["stats"]["max"], 12)

    def test_malformed_import_rollback_and_version_check(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            db = LotDatabase(root / "Lot_Data")
            original = make_asc(root / "partial.asc", "TNO=500 X=1 Y=2 FBC BY BLK= 0 1\n")
            with self.assertRaisesRegex(ValueError, "expected 256"):
                db.import_file(original, lambda _: None)
            self.assertEqual(db.catalog()["lots"], [])
            good = make_asc(root / "valid.asc", "TNO=500 X=1 Y=2 FCNTD=0\n")
            db.import_file(good, lambda _: None)
            different = make_asc(root / "duplicate.asc", "TNO=500 X=1 Y=2 FCNTD=1\n")
            with self.assertRaisesRegex(ValueError, "already has valid.asc"):
                db.import_file(different, lambda _: None)
            self.assertEqual(query(db, 500, "FBC")["stats"]["min"], 0)
            with closing(sqlite3.connect(db.path)) as check:
                check.execute("PRAGMA user_version=999")
            with self.assertRaisesRegex(ValueError, "format version 999"):
                db.catalog()


    def test_legacy_database_and_prefix_wafer_selection(self):
        with TemporaryDirectory() as location:
            root = Path(location)
            db = LotDatabase(root / "Lot_Data")
            for lot, wafer, value in (("FAX001AA", 1, 10), ("FAX001BB", 2, 40), ("FAX002AA", 2, 90)):
                source = make_asc(root / (lot + ".asc"), f"TNO=500 X=1 Y=2 CURRENT={value} UA\n",
                                  lot=lot, wafer=wafer)
                db.import_file(source, lambda _: None)
            with closing(sqlite3.connect(db.path)) as sql:
                sql.executescript("DROP TABLE reports; PRAGMA user_version=1;")
            self.assertEqual(len(db.catalog(key="FAX001")["sources"]), 2)
            folder = db.output_folder("FAX001AA", "address")
            folder.mkdir(parents=True)
            file = folder / "report.xlsx"
            file.write_bytes(b"test report")
            db.register_output("FAX001AA", "address", file, [1])
            self.assertEqual(db.catalog(key="FAX001")["outputs"][0]["wafers"], [1])
            self.assertEqual(db.analyze({"key": "FAX001", "wafers": [2], "tno": 500, "kind": "CURRENT"})["stats"]["median"], 40)
            self.assertEqual(db.analyze({"key": "FAX002", "wafers": [2], "tno": 500, "kind": "CURRENT"})["stats"]["median"], 90)
            copied = LotDatabase(root / "new" / "Lot_Data")
            shutil.copytree(db.folder, copied.folder)
            entry = copied.catalog(key="FAX001")["outputs"][0]
            self.assertEqual(copied.output_file(entry["id"]).read_bytes(), b"test report")


    def test_archive_multiple_versions_for_same_wafer_and_step(self):
        with TemporaryDirectory() as location:
            root = Path(location)
            db = LotDatabase(root / "Lot_Data")
            for version, value in (("EA",10),("EB",20)):
                raw = root / f"demo_{version}_WT1.asc"
                raw.write_text(f"LOT=LOT900A WNO=01 STEP=1\nProgram=VER_{version}\n"
                               f"TNO=500 X=1 Y=1 CURRENT={value} UA\n")
                db.import_file(raw, lambda _: None)
            self.assertEqual(query(db,500,"CURRENT",version="EA")["stats"]["mean"],10)
            self.assertEqual(query(db,500,"CURRENT",version="EB")["stats"]["mean"],20)
            path = db.output_folder("LOT900", "address") / "old.xlsx"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"legacy")
            db.register_output("LOT900", "address", path, [7])
            self.assertEqual(
                [(card["lot"], card["version"], card["wafers"]) for card in db.catalog()["lots"]],
                [("LOT900", "EA", 1), ("LOT900", "EB", 1), ("LOT900", None, 1)],
            )

    def test_v2_index_migration_preserves_originals_and_report(self):
        with TemporaryDirectory() as location:
            root = Path(location)
            db = LotDatabase(root / "Lot_Data")
            raw = make_asc(root / "source.asc","TNO=500 X=1 Y=2 FCNTD=0\n")
            entry = db.import_file(raw, lambda _: None)
            path = db.output_folder("LOT900","address") / "report.xlsx"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"test workbook")
            db.register_output("LOT900","address",path,[1])
            with closing(sqlite3.connect(db.path)) as sql:
                sql.executescript("ALTER TABLE reports DROP COLUMN version; PRAGMA user_version=2;")
            self.assertIsNone(db.catalog(key="LOT900")["outputs"][0]["version"])
            db.import_file(raw, lambda _: None)
            self.assertTrue(db.output_file(db.catalog(key="LOT900")["outputs"][0]["id"]).exists())
            restored = root / "saved.asc"
            db.export_original(entry["id"], restored)
            self.assertEqual(restored.read_bytes(),raw.read_bytes())
            with closing(sqlite3.connect(db.path)) as sql:
                self.assertEqual(sql.execute("PRAGMA foreign_key_check").fetchall(),[])


    def test_compare_lots_by_source_and_bin_on_common_edges(self):
        with TemporaryDirectory() as location:
            root = Path(location)
            db = LotDatabase(root / "Lot_Data")
            for key, wafer, step, start in (("FAX001", 1, 8540, 10), ("FAX002", 1, 10, 30), ("FAX002", 2, 10, 90)):
                source = make_asc(root / f"{key}_{wafer}_WT1.asc",
                                  "TNO=500\n" + "".join(f"X={i} Y=1 CURRENT={start+i} UA\n" for i in range(12)),
                                  lot=key + "0T0", wafer=wafer, step=step)
                db.import_file(source, lambda _: None)
            catalog = db.catalog(keys=["FAX001", "FAX002"])
            ids = [row["id"] for row in catalog["sources"] if row["wafer"] == 1]
            data = db.analyze({"sources": ids, "tno": 500, "kind": "CURRENT"})
            self.assertEqual(data["stats"]["n"], 24)
            self.assertEqual([row["n"] for row in data["batches"]], [12, 12])
            self.assertEqual([row["lot"] for row in data["batches"]], ["FAX001", "FAX002"])
            self.assertEqual([row["median"] for row in data["groups"]], [15.5, 35.5])
            self.assertEqual(
                [(row["lot"], row["wafer"], row["wt"], row["version"]) for row in data["groups"]],
                [("FAX001", 1, 1, "EA"), ("FAX002", 1, 1, "EA")],
            )
            columns = data["histogram"]["bins"]
            for batch in data["batches"]:
                bins = batch["histogram"]["bins"]
                self.assertEqual([bin_["left"] for bin_ in bins], [bin_["left"] for bin_ in columns])
                self.assertEqual(sum(bin_["count"] for bin_ in bins), 12)
                self.assertEqual(batch["ecdf"][-1][1], 1)


    def test_compact_existing_vectors_preserves_data_and_original_asc(self):
        with TemporaryDirectory() as location:
            root = Path(location)
            db = LotDatabase(root / "Lot_Data")
            vector = [0] * 255 + [99]
            payload = " ".join(map(str, vector))
            raw = make_asc(root / "legacy_WT1.asc", "".join(
                f"TNO=350 DUT=9 X={x} Y=1 FBC BY BLK= {payload}\n" for x in range(120)))
            source = db.import_file(raw, lambda _: None)["id"]
            with db.connection() as sql:
                self.assertLess(sql.execute("SELECT MAX(length(data)) FROM vectors").fetchone()[0], VECTOR.size)
            with closing(sqlite3.connect(db.path)) as sql, sql:
                rows = sql.execute("SELECT source,tno,x,y,data FROM vectors").fetchall()
                sql.executemany("UPDATE vectors SET data=? WHERE source=? AND tno=? AND x=? AND y=?",
                                ((raw_vector(data), sid, tno, x, y) for sid, tno, x, y, data in rows))
                sql.execute("PRAGMA user_version=3")
            spec = {"sources": [source], "tno": 350, "kind": "FBC by BLK", "blk": 255}
            old = db.analyze(spec)
            before, after = db.compact(lambda _: None)
            self.assertLess(after, before)
            self.assertEqual(db.analyze(spec), old)
            self.assertEqual(old["stats"]["median"], 99)
            restored = root / "export.asc"
            db.export_original(source, restored)
            self.assertEqual(restored.read_bytes(), raw.read_bytes())

    def test_source_cache_reuses_measurements_across_wafer_selections(self):
        with TemporaryDirectory() as location:
            root = Path(location)
            db = LotDatabase(root / "Lot_Data")
            ids = []
            for wafer in (1, 2):
                raw = make_asc(root / f"wafer{wafer}_WT1.asc", f"TNO=500 X=1 Y=1 CURRENT={wafer} UA\n", wafer=wafer)
                ids.append(db.import_file(raw, lambda _: None)["id"])
            spec = {"sources": ids, "tno": 500, "kind": "CURRENT"}
            self.assertEqual(db.analyze(spec)["stats"]["median"], 1.5)
            with patch.object(db, "connection", wraps=db.connection) as connect:
                self.assertEqual(db.analyze({**spec, "sources": ids[1:]})["stats"]["median"], 2)
                self.assertEqual(db.analyze(spec)["stats"]["n"], 2)
                connect.assert_not_called()
