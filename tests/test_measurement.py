from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import load_workbook

import app
from measurement import MeasurementConfig, paste_config, run_measurement


DEMO = app.MEASUREMENT_DEMO
EXCEL_ROWS = ('TNO\tCurrent unit\tItem name\tMap borders\r\n'
              '500\tµA\tISB example\t#25\r\n501\t\tFail count example\t#01\r\n'
              '502\t\t"Minimum voltage\tname"\r\n')


class MeasurementTests(TestCase):
    def test_excel_paste_and_optional_columns(self):
        result = paste_config(EXCEL_ROWS)
        self.assertEqual(result["wafer_order"], [25, 1])
        self.assertEqual(result["rows"][2], {"tno": 502, "unit": "", "name": "Minimum voltage\tname"})
        self.assertEqual(paste_config("350\n351\n")["rows"][1], {"tno": 351, "unit": "", "name": ""})
        with self.assertRaisesRegex(ValueError, "conflicting current units"):
            paste_config("500\tuA\n500\tmA\n")

    def test_demo_multi_lot_and_excel_output(self):
        config = MeasurementConfig.create(**paste_config(EXCEL_ROWS))
        names = ("01_step30.asc", "25.asc", "lotB.asc", "01.asc")
        with TemporaryDirectory() as destination:
            path, summary = run_measurement([str(DEMO / name) for name in names], destination, config,
                                            lambda _: None, include_plots=True)
            self.assertIn("24 source records", summary)
            self.assertIn("2lots_3pcs", path.name)
            with ZipFile(path) as zipped:
                self.assertTrue(any(name.startswith("xl/media/") for name in zipped.namelist()))
            with path.open("rb") as source:
                book = load_workbook(source)
                try:
                    self.assertIn("L02_#01", book.sheetnames)
                    self.assertEqual(book["Index"]["H2"].hyperlink.location, "'L01_Import Info'!A1")
                    self.assertEqual(book["Index"]["H3"].value, "Wafer #25")
                    wafer = book["L01_#01"]
                    self.assertEqual([cell.value for cell in wafer[2]][:7], ["X", "Y", "CAT WT1", "CAT WT2", 500, 501, 502])
                    self.assertEqual([cell.value for cell in wafer[3]][:7], [2, 3, 2, 3, 12, 0, "Pass"])
                    self.assertEqual(wafer["G5"].value, 0.58)
                    self.assertEqual([cell.value for cell in wafer[3]][7:], [12, 0, "Pass"])
                    self.assertIn("WT1 | CURRENT | uA | ISB example", wafer["E2"].comment.text)
                    records = list(book["L01_Records"].values)[1:]
                    self.assertFalse(any(record[4] == 5000 for record in records))
                    self.assertTrue(any("CURRENT= 0.012 MA" in record[-1] for record in records))
                    self.assertEqual(book["L01_T500 WT1"]["A3"].value, "#25")
                finally:
                    book.close()

    def test_missing_tno_and_raw_continuation(self):
        config = MeasurementConfig.create([{"tno": 500}, {"tno": 999}])
        with TemporaryDirectory() as location:
            file = Path(location) / "sim.asc"
            long_line = "TNO=500 X=-1 Y=2 CURRENT= **** UA " + "a" * 32_810
            file.write_text("LOT=ABC123 WNO=01 STEP=10\n" + long_line, encoding="utf-8")
            path, summary = run_measurement([str(file)], location, config, lambda _: None)
            self.assertIn("1 skipped file-TNO", summary)
            with path.open("rb") as source:
                book = load_workbook(source)
                try:
                    self.assertEqual(book["Import Warnings"]["C2"].value, 999)
                    self.assertEqual(book["Records"]["K2"].value + book["Raw Continuation"]["D2"].value, long_line)
                    chip = book["T500 WT1"]["B5"]
                    self.assertEqual(chip.value, "-")
                    self.assertTrue(chip.fill.fgColor.rgb.endswith("C62828"))
                finally:
                    book.close()

    def test_measurement_does_not_replace_active_wafer(self):
        wafer = object()
        state = {"wafer": wafer}
        with patch.object(app, "STATE", state), patch.object(app, "run_measurement") as run:
            run.return_value = (Path("report.xlsx"), "1 report / 2 files")
            app.run_job("measurement", {"paths": ["a.asc", "b.asc"], "folder": "reports", "rows": [{"tno": 500}]})
            run.assert_called_once_with(["a.asc", "b.asc"], "reports", MeasurementConfig.create([{"tno": 500}]),
                                        app.progress, include_plots=False)
        self.assertIs(state["wafer"], wafer)
        self.assertEqual(state["output"], ["report.xlsx"])
        self.assertEqual(state["message"], "1 report / 2 files")
