"""Run the bundled SRAM Wafer Measurement engine in desktop Excel."""
from __future__ import annotations

from contextlib import suppress
from pathlib import Path
import os


ROOT = Path(__file__).resolve().parent
VERSION = "2.8.12"
WORKBOOK = ROOT / "measurement" / f"SRAM_Wafer_Measurement_v{VERSION}.xlsm"


def _workbook_path() -> Path:
    if os.name != "nt":
        raise ValueError("Wafer Measurement requires Windows and desktop Microsoft Excel.")
    if not WORKBOOK.is_file():
        raise ValueError(f"The Measurement v{VERSION} workbook is missing from this installation.")
    return WORKBOOK


def open_configuration() -> None:
    os.startfile(_workbook_path())


def _result(message: str, parent: Path) -> tuple[Path, str]:
    if message.startswith("ERROR "):
        raise ValueError(message[6:].strip())
    summary, separator, folder = message.rpartition("\n")
    if not separator or not summary.startswith("1 report / "):
        raise ValueError("Excel did not return a completed measurement report.")
    directory = Path(folder.strip()).resolve()
    if directory.parent != parent or not directory.is_dir():
        raise ValueError("Excel returned an unexpected measurement report folder.")
    reports = [path for path in directory.glob("*.xlsx") if not path.name.startswith("~$")]
    if len(reports) != 1 or not reports[0].is_file():
        raise ValueError("The measurement output folder must contain one Excel report.")
    return reports[0], summary.strip()


def _open_excel_workbook(path, pythoncom, dispatch, com_error):
    """Find the exact tool workbook already opened in Excel."""
    context = pythoncom.CreateBindCtx(0)
    running = pythoncom.GetRunningObjectTable()
    expected = os.path.normcase(str(path))
    for moniker in running.EnumRunning():
        with suppress(com_error):
            display = moniker.GetDisplayName(context, None)
            if os.path.normcase(display) == expected:
                book = dispatch(running.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch))
                if os.path.normcase(str(book.FullName)) == expected:
                    return book
    return None


def run_measurement(paths: list[str], destination: str | None, progress) -> tuple[Path, str]:
    template = _workbook_path()
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        raise ValueError("Select at least one ASC file.")
    sources = list(dict.fromkeys(Path(p).resolve() for p in paths))
    for source in sources:
        if source.suffix.lower() != ".asc" or not source.is_file() or "|" in str(source):
            raise ValueError(f"Invalid ASC source: {source}")
    parent = Path(destination).resolve() if destination else sources[0].parent
    if not parent.is_dir():
        raise ValueError("Select an existing measurement output folder.")

    try:
        import pythoncom
        from pywintypes import com_error
        from win32com.client import Dispatch, DispatchEx
    except ImportError as exc:
        raise ValueError("The Excel integration is missing. Start Studio using its Windows launcher.") from exc

    pythoncom.CoInitialize()
    excel = workbook = None
    opened_excel = False
    try:
        progress(f"Opening Measurement v{VERSION} in Excel")
        workbook = _open_excel_workbook(template, pythoncom, Dispatch, com_error)
        if workbook is None:
            excel = DispatchEx("Excel.Application")
            opened_excel = True
            excel.Visible = True
            # Use the same macro settings as interactive Excel.
            excel.AutomationSecurity = 2  # msoAutomationSecurityByUI
            workbook = excel.Workbooks.Open(str(template), UpdateLinks=0)
        else:
            excel = workbook.Application
            excel.Visible = True
        macro = "'" + workbook.Name.replace("'", "''") + "'!Measurement.VerifyBatch"
        progress(f"Measuring {len(sources)} ASC files. Follow the detailed progress in Excel.")
        message = excel.Run(macro, "|".join(map(str, sources)), str(parent), True, 65536)
        return _result(str(message), parent)
    except com_error as exc:
        details = exc.excepinfo[2] if exc.excepinfo and exc.excepinfo[2] else str(exc)
        if excel is None:
            raise ValueError(f"Could not start desktop Microsoft Excel. {details}") from exc
        raise ValueError(
            f"Excel could not run Measurement v{VERSION}. {details}\n"
            "Check the open Measurement workbook and your organization's macro policy, then retry."
        ) from exc
    finally:
        if opened_excel and workbook is None:
            with suppress(com_error):
                if excel.Workbooks.Count == 0:
                    excel.Quit()
        # Keep Config and any report open for user action, including macro prompts.
        workbook = excel = None
        pythoncom.CoUninitialize()
