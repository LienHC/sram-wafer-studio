"""Managed chart saves preserve bytes and previous exports."""
import base64
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import DesktopAPI, chart_image_bytes
from lot_database import LotDatabase

SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"><text x="1" y="20">≥1.20 V</text></svg>'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aV1sAAAAASUVORK5CYII=')


class TestChartImageExport(unittest.TestCase):
    def test_bytes_preserve_svg_unicode_and_png(self):
        self.assertEqual(chart_image_bytes(dict(format='svg', content=SVG)), SVG.encode())
        self.assertEqual(chart_image_bytes(dict(format='png', content=base64.b64encode(PNG).decode())), PNG)

    def test_rejects_invalid_formats_and_payloads(self):
        for data in (dict(format='pdf',content=SVG),dict(format='svg',content='<html/>'),
                     dict(format='svg',content='<svg'),dict(format='png',content='!'),
                     dict(format='png',content=base64.b64encode(b'not png').decode()),
                     dict(format='svg',content='<!DOCTYPE svg>'+SVG)):
            with self.subTest(data=data), self.assertRaises(ValueError):
                chart_image_bytes(data)

    def test_managed_save_registers_the_chart_and_avoids_overwrites(self):
        wafer = SimpleNamespace(phases=[SimpleNamespace(source=SimpleNamespace(lot="FAX999XYZ", wafer=7, version="EA"))])
        with tempfile.TemporaryDirectory() as folder:
            db = LotDatabase(Path(folder) / "Lot_Data")
            with patch("app.LOT_DB", db), patch("app.STATE", {"wafer": wafer}):
                api = DesktopAPI()
                for format, content, expected in (("svg", SVG, SVG.encode()), ("png", base64.b64encode(PNG).decode(), PNG)):
                    result = api.request("save-chart", {"format": format, "content": content, "filename": "Chart." + format})
                    path = Path(result["path"])
                    self.assertEqual(path.parent, db.folder / "FAX999" / "Charts")
                    self.assertEqual(path.read_bytes(), expected)
                    again = api.request("save-chart", {"format": format, "content": content, "filename": "Chart." + format})
                    self.assertNotEqual(again["path"], str(path))
            outputs = db.catalog(key="FAX999")["outputs"]
            self.assertEqual(len(outputs), 4)
            self.assertEqual(outputs[0]["wafers"], [7])
            self.assertTrue(db.output_file(outputs[0]["id"]).is_file())

    def test_missing_scope_does_not_write(self):
        with patch("app.STATE", {"wafer": None}), patch("app.NamedTemporaryFile") as temporary:
            self.assertIn("bridge_error", DesktopAPI().request("save-chart", {"format": "svg", "content": SVG}))
            temporary.assert_not_called()

    def test_write_failure_preserves_existing_file_and_cleans_temp(self):
        wafer = SimpleNamespace(phases=[SimpleNamespace(source=SimpleNamespace(lot="FAX999XYZ", wafer=7, version="EA"))])
        with tempfile.TemporaryDirectory() as folder:
            db = LotDatabase(Path(folder) / "Lot_Data")
            path = db.output_folder("FAX999", "chart") / "image.svg"
            path.parent.mkdir(parents=True)
            path.write_text("original")
            with patch("app.LOT_DB", db), patch("app.STATE", {"wafer": wafer}), patch("app.Path.replace", side_effect=OSError("disk error")):
                response = DesktopAPI().request("save-chart", {"format": "svg", "content": SVG, "filename": path.name})
            self.assertIn("bridge_error", response)
            self.assertEqual(path.read_text(), "original")
            self.assertFalse(list(path.parent.glob(".sram-chart-*")))


if __name__=='__main__':
    unittest.main()
