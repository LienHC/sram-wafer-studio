"""Write the native Wafer Measurement XLSX report."""
from collections import Counter, defaultdict
from io import BytesIO
from xlsxwriter.utility import xl_rowcol_to_cell

from xlsxwriter import Workbook

from measurement import KINDS, OVER_RANGE, report_title


ROW_LIMIT = 1_048_576
COL_LIMIT = 16_384
BAND_COLORS = ("#DCEFED", "#B8DDD6", "#9CCBC1", "#FFF2CC",
               "#FFD98A", "#F9BA72", "#F39B78", "#F47D76")


def display(kind, value):
    if value == OVER_RANGE:
        return "-"
    if kind == "VMIN":
        if value == 99.99:
            return "Pass"
        if value == -99.99:
            return "-"
    return value


def title(ws, row, last_col, text, style):
    if last_col:
        ws.merge_range(row, 0, row, last_col, text, style)
    else:
        ws.write(row, 0, text, style)
    ws.set_row(row, 21)


def link(ws, row, col, target, label, target_row=0):
    ws.write_url(row, col, f"internal:'{target}'!A{target_row + 1}", string=label)


def table(book, name, headers, styles, widths=()):
    ws = book.add_worksheet(name)
    ws.hide_gridlines(2)
    ws.freeze_panes(1, 0)
    ws.write_row(0, 0, headers, styles["head"])
    ws.set_column(0, len(headers) - 1, 14)
    for col, width in enumerate(widths):
        ws.set_column(col, col, width)
    return ws


def style_book(book):
    return {
        "head": book.add_format({"bold": True, "bg_color": "#18334B", "font_color": "#FFFFFF",
                                 "align": "center", "valign": "vcenter"}),
        "section": book.add_format({"bold": True, "bg_color": "#DDEBF7", "font_color": "#18334B"}),
        "cell": book.add_format({"align": "center", "valign": "vcenter"}),
        "grid": book.add_format({"align": "center", "border": 1, "border_color": "#B7C4CE"}),
        "pass": book.add_format({"align": "center", "bg_color": "#DCEFED"}),
        "overrange": book.add_format({"align": "center", "border": 1, "border_color": "#B7C4CE",
                                      "bg_color": "#C62828", "font_color": "#FFFFFF"}),
        "raw": book.add_format({"font_name": "Consolas", "font_size": 9}),
        "bands": [book.add_format({"bg_color": color}) for color in BAND_COLORS],
    }


def ordered_wafers(lot, config):
    available = {source.wafer for _, source in lot.sources}
    return [w for w in dict.fromkeys((*config.wafer_order, *sorted(available))) if w in available]


def wafer_details(book, prefix, lot, series, wafers, config, styles, version):
    for wafer in wafers:
        sources = [src for _, src in lot.sources if src.wafer == wafer]
        wts = sorted({src.wt for src in sources})
        wafer_series = [key for key in series if key[0] in wts]
        leading = 2 + len(wts)
        cols = leading + len(wafer_series)
        if cols > COL_LIMIT:
            raise ValueError("Too many measurement columns for an Excel wafer detail sheet.")
        ws = book.add_worksheet(f"{prefix}#{wafer:02}")
        ws.hide_gridlines(2)
        ws.set_column(0, cols - 1, 12)
        ws.freeze_panes(2, leading)
        name = report_title(sources[0].lot, [wafer], wts, version)
        title(ws, 0, cols - 1, name, styles["section"])
        ws.write_row(1, 0, ["X", "Y", *(f"CAT WT{wt}" for wt in wts)], styles["head"])
        for col, (wt, tno, kind) in enumerate(wafer_series, leading):
            ws.write(1, col, tno, styles["head"])
            comment = " | ".join(filter(None, (f"WT{wt}", kind, config.unit(tno, kind), config.items[tno][1])))
            ws.write_comment(1, col, comment)
        for row, (x, y) in enumerate(sorted(lot.shape[wafer]), 2):
            if row >= ROW_LIMIT:
                raise ValueError("A wafer detail sheet exceeds Excel's row limit.")
            ws.write_row(row, 0, [x, y, *(lot.categories.get((wafer, wt, x, y)) for wt in wts)], styles["cell"])
            for col, key in enumerate(wafer_series, leading):
                if (wafer, x, y) in lot.values[key]:
                    ws.write(row, col, display(key[2], lot.values[key][wafer, x, y]), styles["cell"])
        ws.autofilter(1, 0, 1 + len(lot.shape[wafer]), cols - 1)


def numeric_values(values, kind):
    return [number for value in values if isinstance(number := display(kind, value), (int, float))]


def write_map(book, name, wafer_order, values, shape, kind, styles, lot_id, wt, version):
    wafers = [wafer for wafer in wafer_order if any(chip[0] == wafer for chip in values)]
    all_coords = set().union(*(shape[w] for w in wafers))
    min_x, max_x = min(x for x, _ in all_coords), max(x for x, _ in all_coords)
    min_y, max_y = min(y for _, y in all_coords), max(y for _, y in all_coords)
    width, height = max_x - min_x + 1, max_y - min_y + 1
    tiles = min(5, len(wafers))
    if (width + 2) * tiles > COL_LIMIT or (height + 4) * ((len(wafers) + 4) // 5) + 2 > ROW_LIMIT:
        raise ValueError(f"Wafer coordinates are too far apart for map {name}.")
    ws = book.add_worksheet(name)
    ws.hide_gridlines(2)
    ws.freeze_panes(1, 0)
    numbers = numeric_values(values.values(), kind)
    minimum, maximum = (min(numbers), max(numbers)) if numbers else (0, 0)
    title(ws, 0, max(4, min(tiles * (width + 2) - 2, 12)), report_title(lot_id, wafers, [wt], version), styles["head"])
    for tile in range(tiles):
        start = tile * (width + 2)
        ws.set_column(start, start, 5)
        ws.set_column(start + 1, start + width, 9)
        ws.set_column(start + width + 1, start + width + 1, 2)
    by_wafer_y = {}
    for wafer in wafers:
        by_y = defaultdict(list)
        for x, y in shape[wafer]:
            by_y[y].append(x)
        by_wafer_y[wafer] = by_y
    for pos in range(0, len(wafers), 5):
        group = wafers[pos:pos + 5]
        base = 2 + (pos // 5) * (height + 4)
        for tile, wafer in enumerate(group):
            col = tile * (width + 2)
            ws.merge_range(base, col, base, col + width, f"#{wafer:02}", styles["section"])
        for tile in range(len(group)):
            ws.write_row(base + 1, tile * (width + 2) + 1, range(min_x, max_x + 1), styles["cell"])
        for offset, y in enumerate(range(min_y, max_y + 1)):
            row = base + 2 + offset
            for tile, wafer in enumerate(group):
                col = tile * (width + 2)
                ws.write(row, col, y, styles["cell"])
                for x in by_wafer_y[wafer].get(y, ()):
                    raw = values.get((wafer, x, y))
                    style = styles["overrange"] if raw == OVER_RANGE else styles["grid"]
                    ws.write(row, col + 1 + x - min_x, display(kind, raw), style)
        if numbers:
            for tile in range(len(group)):
                col = tile * (width + 2) + 1
                box = (base + 2, col, base + height + 1, col + width - 1)
                for band, fmt in enumerate(styles["bands"] if maximum != minimum else styles["bands"][:1]):
                    cutoff = minimum + (maximum - minimum) * (band + 1) / len(BAND_COLORS)
                    cell = xl_rowcol_to_cell(box[0], box[1])
                    ws.conditional_format(*box, {"type": "formula",
                                                 "criteria": f"=AND(ISNUMBER({cell}),{cell}<={cutoff:.15g})",
                                                 "format": fmt, "stop_if_true": True})
        for tile in range(len(group)):
            col = tile * (width + 2) + 1
            box = (base + 2, col, base + height + 1, col + width - 1)
            if kind == "VMIN":
                ws.conditional_format(*box, {"type": "cell", "criteria": "==", "value": '"Pass"',
                                              "format": styles["pass"]})


def insert_plot(ws, row, label, kind, unit, values, wafers):
    from matplotlib.figure import Figure

    data = [(f"#{wafer:02}", numeric_values((v for chip, v in values.items() if chip[0] == wafer), kind))
            for wafer in wafers]
    data = [(name, numbers) for name, numbers in data if numbers]
    if not data:
        return 0
    fig = Figure(figsize=(7.1, 3), dpi=110, layout="tight")
    ax = fig.subplots()
    ax.boxplot([numbers for _, numbers in data], patch_artist=True,
               boxprops={"facecolor": "#B8DDD6"}, medianprops={"color": "#18334B", "linewidth": 1.6})
    ax.set_xticks(range(1, len(data) + 1), [name for name, _ in data])
    ax.set_title(" ".join(label.split()))
    units = {"CURRENT": f"Current ({unit})", "FBC": "Fail Bit Count", "VMIN": "Vmin (V)"}
    ax.set_ylabel(units[kind])
    ax.grid(axis="y", alpha=0.25)
    image = BytesIO()
    fig.savefig(image, format="png")
    image.seek(0)
    ws.insert_image(row, 0, "box-plot.png", {"image_data": image, "description": label})
    return 19


def write_list(book, name, keys, lot, order, config, styles, include_plots, version):
    ws = book.add_worksheet(name)
    ws.hide_gridlines(2)
    ws.set_column(0, len(order) + 1, 13)
    rows = {}
    row = 0
    for wt, tno, kind in keys:
        values = lot.values[wt, tno, kind]
        wafers = [w for w in order if any(chip[0] == w for chip in values)]
        coords = sorted({(x, y) for _, x, y in values})
        scope = report_title(lot.sources[0][1].lot, wafers, [wt], version)
        label = " | ".join(filter(None, (scope, f"TNO {tno}", kind,
                                         config.unit(tno, kind), config.items[tno][1])))
        if row + len(coords) + (22 if include_plots else 3) >= ROW_LIMIT:
            raise ValueError(f"Measurement list {name} exceeds Excel's row limit.")
        rows[wt, tno, kind] = row
        title(ws, row, len(wafers) + 1, label, styles["section"])
        ws.write_row(row + 1, 0, ["X", "Y", *(f"#{w:02}" for w in wafers)], styles["head"])
        row += 2
        for x, y in coords:
            ws.write_row(row, 0, [x, y, *(display(kind, values.get((w, x, y))) for w in wafers)], styles["cell"])
            row += 1
        if include_plots:
            row += insert_plot(ws, row + 1, label, kind, config.unit(tno, kind), values, wafers)
        row += 1
    return rows


def write_provenance(book, prefix, lot, series, config, styles):
    info = table(book, prefix + "Import Info", ("LOT", "Wafer", "STEP", "WT", "Source ASC"),
                 styles, (22, 12, 14, 10, 90))
    index = table(book, prefix + "Import Index", ("WT", "TNO", "Type", "Unit", "Item Name", "Measurements"),
                  styles, (10, 12, 14, 10, 36, 18))
    warnings = table(book, prefix + "Import Warnings", ("Source ASC", "WT", "TNO", "Warning"),
                     styles, (86, 10, 12, 55))
    skipped = 0
    for row, (_, src) in enumerate(lot.sources, 1):
        info.write_row(row, 0, [src.lot, src.wafer, src.step, f"WT{src.wt}", str(src.path)])
        for tno in config.items:
            if tno not in src.found:
                skipped += 1
                if skipped >= ROW_LIMIT:
                    raise ValueError("Too many missing-TNO warnings for Excel.")
                warnings.write_row(skipped, 0, [str(src.path), f"WT{src.wt}", tno, "No matching measurement record"])
    for row, (wt, tno, kind) in enumerate(series, 1):
        index.write_row(row, 0, [f"WT{wt}", tno, kind, config.unit(tno, kind), config.items[tno][1],
                                 len(lot.values[wt, tno, kind])])
    write_records(book, prefix, lot, styles)
    return skipped


def split_raw(raw):
    # Excel counts UTF-16 code units when reading cell text.
    while raw:
        chunk = raw[:32767]
        excess = len(chunk.encode("utf-16-le")) // 2 - 32767
        if excess > 0:
            chunk = chunk[:-excess]
        yield chunk
        raw = raw[len(chunk):]


def write_records(book, prefix, lot, styles):
    headers = ("Source ASC", "Line", "WT", "Wafer", "TNO", "X", "Y", "Type", "Value", "Unit", "Raw Line")
    widths = (62, 10, 9, 9, 12, 8, 8, 14, 14, 10, 100)
    name = prefix + "Records"
    ws = table(book, name, headers, styles, widths)
    continuation = None
    extra_count = 0
    for index, (src, source_line, tno, x, y, kind, value, unit, raw) in enumerate(lot.entries()):
        page, row = divmod(index, ROW_LIMIT - 1)
        if not row and page:
            name = f"{prefix}Records {page + 1}"
            ws = table(book, name, headers, styles, widths)
        ws.write_row(row + 1, 0, [str(src.path), source_line, f"WT{src.wt}", src.wafer,
                                  tno, x, y, kind, display(kind, value), unit])
        chunks = iter(split_raw(raw))
        ws.write(row + 1, 10, next(chunks, ""), styles["raw"])
        for part, chunk in enumerate(chunks, 2):
            extra_page, extra_row = divmod(extra_count, ROW_LIMIT - 1)
            if continuation is None or not extra_row:
                suffix = f" {extra_page + 1}" if extra_page else ""
                continuation = table(book, prefix + "Raw Continuation" + suffix,
                                     ("Records", "Row", "Part", "Raw Line"), styles, (20, 12, 10, 100))
            continuation.write_row(extra_row + 1, 0, [name, row + 2, part, chunk])
            extra_count += 1


def write_report(path, lots, config, progress, include_plots, *, version=None):
    with Workbook(path, {"constant_memory": True, "tmpdir": str(path.parent),
                         "strings_to_formulas": False, "strings_to_urls": False}) as book:
        styles = style_book(book)
        index = table(book, "Index", ("LOT", "WT", "TNO", "Type", "Unit", "Item Name", "Map", "List"),
                      styles, (18, 10, 12, 14, 10, 36, 15, 15))
        index_row, wafer_count, skipped = 1, 0, 0
        sequence = {tno: pos for pos, tno in enumerate(config.items)}
        for pos, (lot_id, lot) in enumerate(lots.items(), 1):
            lot_key = lot_id[:6].upper()
            progress(f"Building report · Lot {pos}/{len(lots)}: {lot_key}")
            lot.collect()
            wafers = ordered_wafers(lot, config)
            wafer_count += len(wafers)
            prefix = f"L{pos:02}_" if len(lots) > 1 else ""
            series = sorted(lot.values, key=lambda key: (key[0], sequence[key[1]], KINDS.index(key[2])))
            if index_row + len(series) + len(wafers) + 1 >= ROW_LIMIT:
                raise ValueError("The measurement index exceeds Excel's row limit.")
            wafer_details(book, prefix, lot, series, wafers, config, styles, version)
            index.write(index_row, 0, lot_key)
            link(index, index_row, 7, prefix + "Import Info", "Import Info")
            index_row += 1
            for wafer in wafers:
                link(index, index_row, 7, f"{prefix}#{wafer:02}", f"Wafer #{wafer:02}")
                index_row += 1
            keys_by_tno = defaultdict(list)
            names = Counter((wt, tno) for wt, tno, _ in series)
            maps = {}
            for key in series:
                wt, tno, kind = key
                keys_by_tno[tno].append(key)
                base = f"{prefix}T{tno} WT{wt}"
                maps[key] = base + (f" {kind}" if names[wt, tno] > 1 else "")
                write_map(book, maps[key], wafers, lot.values[key], lot.shape, kind, styles, lot_id, wt, version)
            lists = {}
            for tno in config.items:
                if keys := keys_by_tno.get(tno):
                    name = f"{prefix}List T{tno}"
                    for key, row in write_list(book, name, keys, lot, wafers, config, styles, include_plots, version).items():
                        lists[key] = name, row
            for key in series:
                wt, tno, kind = key
                index.write_row(index_row, 0, [lot_key, f"WT{wt}", tno, kind, config.unit(tno, kind),
                                                config.items[tno][1]])
                link(index, index_row, 6, maps[key], "Map")
                link(index, index_row, 7, lists[key][0], "List", lists[key][1])
                index_row += 1
            skipped += write_provenance(book, prefix, lot, series, config, styles)
            lot.values.clear()
            lot.coords.clear()
            lot.shape.clear()
            lot.categories.clear()
        return wafer_count, skipped
