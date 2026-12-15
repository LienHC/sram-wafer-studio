from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import app
from measurement import _result


class MeasurementTests(TestCase):
    def test_result_ignores_excel_lock_file(self):
        with TemporaryDirectory() as location:
            parent = Path(location).resolve()
            folder = parent / "measurement"
            folder.mkdir()
            report = folder / "report.xlsx"
            report.touch()
            (folder / "~$report.xlsx").touch()
            summary = "1 report / 2 files"
            self.assertEqual(_result(summary + "\r\n" + str(folder), parent), (report, summary))

    def test_original_engine_error_is_retained(self):
        with self.assertRaisesRegex(ValueError, "Invalid VMIN value"):
            _result("ERROR Invalid VMIN value", Path.cwd())

    def test_measurement_does_not_replace_active_wafer(self):
        wafer = object()
        state = {"wafer": wafer}
        with patch.object(app, "STATE", state), patch.object(app, "run_measurement") as run:
            run.return_value = (Path("report.xlsx"), "1 report / 2 files")
            app.run_job("measurement", {"paths": ["a.asc", "b.asc"], "folder": "reports"})
            run.assert_called_once_with(["a.asc", "b.asc"], "reports", app.progress)
        self.assertIs(state["wafer"], wafer)
        self.assertEqual(state["output"], ["report.xlsx"])
        self.assertEqual(state["message"], "1 report / 2 files")
