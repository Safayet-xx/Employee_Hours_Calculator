import io
import re
from datetime import datetime, time as dt_time

import pandas as pd
from django.http import HttpResponse
from django.shortcuts import render

# "Day 1", "day1", "DAY - 01", " Day_7 " ... -> day number
DAY_HEADER_RE = re.compile(r"^\s*day\s*[-_.:#]?\s*0*(\d{1,2})\s*$", re.IGNORECASE)

# "9:00", "09:00", "9.00", "09:00:00", "9:00 AM", "9:00pm"
TIME_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[:.]\s*(\d{2})(?:\s*[:.]\s*\d{2})?(?:\s*([AaPp])\.?\s*[Mm]\.?)?(?!\d)"
)

# How many rows from the top to search for the "Day N" header row.
HEADER_SEARCH_ROWS = 30

# First-column labels that are never employee names.
NON_NAME_LABELS = {"name", "names", "employee", "employees", "employee name", "staff"}
TOTAL_LABEL_RE = re.compile(r"^(grand\s+)?totals?\b", re.IGNORECASE)


class SheetFormatError(Exception):
    """Raised when the uploaded file cannot be understood."""


def calculate_minutes_worked(entries):
    if len(entries) == 3:
        t1 = datetime.strptime(entries[0], "%H:%M")
        t2 = datetime.strptime(entries[2], "%H:%M")
        total = (t2 - t1).total_seconds() / 60 - 30  # subtract 30 minutes break
        return int(max(total, 0))
    total_minutes = 0
    for i in range(0, len(entries) - 1, 2):
        t1 = datetime.strptime(entries[i], "%H:%M")
        t2 = datetime.strptime(entries[i + 1], "%H:%M")
        diff = (t2 - t1).total_seconds() / 60
        if diff > 0:
            total_minutes += diff
    return int(total_minutes)


def parse_day_header(value):
    """Return the day number for a header cell like 'Day 5', else None."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    match = DAY_HEADER_RE.match(str(value))
    if not match:
        return None
    day = int(match.group(1))
    return day if 1 <= day <= 31 else None


def extract_times(value):
    """Turn a cell into a list of 'HH:MM' strings.

    Accepts text with times separated by new lines, spaces, commas etc.,
    as well as cells Excel stored as real time / datetime values.
    """
    if value is None:
        return []
    if isinstance(value, (datetime, pd.Timestamp)):
        return [value.strftime("%H:%M")]
    if isinstance(value, dt_time):
        return [value.strftime("%H:%M")]
    if not isinstance(value, str):
        return []

    times = []
    for hour, minute, ampm in TIME_RE.findall(value):
        h, m = int(hour), int(minute)
        if ampm:
            ampm = ampm.lower()
            if h == 12:
                h = 0
            if ampm == "p":
                h += 12
        if 0 <= h <= 23 and 0 <= m <= 59:
            times.append(f"{h:02d}:{m:02d}")
    return times


def clean_name(value):
    """Return a cleaned employee name, or None if the cell is not a name."""
    if not isinstance(value, str):
        return None
    name = " ".join(value.split())  # trims and collapses inner whitespace
    if not name:
        return None
    if name.lower() in NON_NAME_LABELS or parse_day_header(name) is not None:
        return None
    if TOTAL_LABEL_RE.match(name):
        return None
    return name


def is_blank(value):
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def read_uploaded_sheets(file):
    """Read every sheet of the uploaded file as raw cells (no header row)."""
    filename = (getattr(file, "name", "") or "").lower()
    try:
        if filename.endswith(".csv"):
            return [pd.read_csv(file, header=None, dtype=object, keep_default_na=False)]
        sheets = pd.read_excel(file, sheet_name=None, header=None, dtype=object)
        return list(sheets.values())
    except Exception as exc:
        raise SheetFormatError(
            "Could not read the file. Please upload an Excel (.xlsx) or CSV file."
        ) from exc


def find_header(raw):
    """Find the row holding the 'Day N' headers.

    Returns (header_row_index, {column_index: day_number}) or None.
    """
    best = None
    for r in range(min(HEADER_SEARCH_ROWS, len(raw))):
        day_cols = {}
        for c in range(raw.shape[1]):
            day = parse_day_header(raw.iat[r, c])
            if day is not None and day not in day_cols.values():
                day_cols[c] = day
        if day_cols and (best is None or len(day_cols) > len(best[1])):
            best = (r, day_cols)
    return best


def build_minutes_data(raw, header_row, day_cols):
    """Collect one record per employee per day that has time entries.

    Times are read from the employee's own row. If a day's times sit one or
    more rows lower (rows with an empty name cell, e.g. merged or shifted
    cells), they are used for that day only when the name row had nothing.
    """
    data = []
    max_day = max(day_cols.values())
    current_name = None
    filled_days = set()

    for r in range(header_row + 1, len(raw)):
        first_cell = raw.iat[r, 0]
        name = clean_name(first_cell)
        if name is not None:
            current_name = name
            filled_days = set()
            continuation = False
        elif is_blank(first_cell) and current_name is not None:
            name = current_name
            continuation = True
        else:
            # Some other label (e.g. "Total") ends the current employee block.
            current_name = None
            continue

        for c, day in day_cols.items():
            val = raw.iat[r, c]
            if is_blank(val):
                continue
            times = extract_times(val)
            if not isinstance(val, str) and not times:
                continue  # numbers or other non-time values
            if continuation and (not times or day in filled_days):
                continue
            filled_days.add(day)
            minutes = calculate_minutes_worked(times)
            data.append({"Employee": name, "Day": day, "Minutes Worked": minutes})
    return data, max_day


def parse_workbook(file):
    sheets = read_uploaded_sheets(file)
    found_header = False
    for raw in sheets:
        raw = raw.where(pd.notna(raw), None) if len(raw) else raw
        header = find_header(raw)
        if header is None:
            continue
        found_header = True
        data, max_day = build_minutes_data(raw, *header)
        if data:
            return data, max_day
    if not found_header:
        raise SheetFormatError(
            'No "Day 1", "Day 2", ... column headers were found in the file.'
        )
    raise SheetFormatError(
        "No employee names with time entries were found under the Day columns. "
        "Names must be in the first column."
    )


def build_summary(data, max_day):
    df_minutes = pd.DataFrame(data)
    df_pivot = df_minutes.pivot_table(
        index="Day", columns="Employee", values="Minutes Worked", aggfunc="sum"
    ).fillna(0).astype(int)
    df_pivot = df_pivot.reindex(range(1, max_day + 1), fill_value=0)
    df_pivot.columns.name = "Employee"

    # Totals
    total_minutes_series = df_pivot.sum()
    df_pivot = df_pivot.astype(object)
    df_pivot.loc['Total (min)'] = total_minutes_series
    df_pivot.loc['Total (hr:min)'] = total_minutes_series.apply(lambda x: f"{int(x // 60)}h {int(x % 60)}m")

    # Grand total
    total_all_minutes = total_minutes_series.sum()
    total_all_hours = int(total_all_minutes // 60)
    total_all_remaining_minutes = int(total_all_minutes % 60)
    grand_total_str = f"{total_all_hours}h {total_all_remaining_minutes}m"
    df_pivot.loc['Grand Total (hr:min)'] = [grand_total_str] + [''] * (len(df_pivot.columns) - 1)
    return df_pivot


def csv_response(csv_text):
    response = HttpResponse(csv_text, content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="minutes_summary.csv"'
    return response


def upload_file_view(request):
    if request.method == 'POST':
        # Download button on the results page sends the already computed CSV back.
        if 'download' in request.POST and request.POST.get('csv_data'):
            return csv_response(request.POST['csv_data'])

        file = request.FILES.get('file')
        if not file:
            return render(request, 'tracker/upload.html', {'error': 'Please choose a file to upload.'})

        try:
            data, max_day = parse_workbook(file)
        except SheetFormatError as exc:
            return render(request, 'tracker/upload.html', {'error': str(exc)})

        df_pivot = build_summary(data, max_day)

        csv_stream = io.StringIO()
        df_pivot.to_csv(csv_stream)
        csv_text = csv_stream.getvalue()

        if 'download' in request.POST:
            return csv_response(csv_text)

        return render(request, 'tracker/results.html', {
            'table_html': df_pivot.to_html(classes="table", index=True),
            'download_available': True,
            'csv_data': csv_text,
        })

    return render(request, 'tracker/upload.html')
