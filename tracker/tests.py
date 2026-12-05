import io
from datetime import time

import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from .views import calculate_minutes_worked, extract_times


def make_xlsx(rows, name="hours.xlsx"):
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False, header=False)
    return SimpleUploadedFile(
        name, buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


class CalculationTests(TestCase):
    def test_three_entries_subtract_break(self):
        self.assertEqual(calculate_minutes_worked(["09:00", "12:00", "17:00"]), 450)

    def test_pairs(self):
        self.assertEqual(calculate_minutes_worked(["09:00", "12:00", "13:00", "17:00"]), 420)

    def test_extract_times_messy(self):
        self.assertEqual(
            extract_times(" 9:00 \r\n12.30\n 1:00 PM ,17:00:00 "),
            ["09:00", "12:30", "13:00", "17:00"],
        )
        self.assertEqual(extract_times(time(8, 5)), ["08:05"])
        self.assertEqual(extract_times("12:15 AM"), ["00:15"])


class UploadTests(TestCase):
    def post(self, upload):
        return self.client.post("/", {"file": upload})

    def assertTotals(self, response, expected):
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "tracker/results.html")
        csv_text = response.context["csv_data"]
        df = pd.read_csv(io.StringIO(csv_text), index_col=0)
        totals = df.loc["Total (min)"].astype(int).to_dict()
        self.assertEqual(totals, expected)
        return df

    def test_original_layout(self):
        rows = [
            ["Name", "Day 1", "Day 2", "Day 3"],
            ["Alice", "09:00\n17:00", "09:00\n12:00\n17:00", None],
            [None, None, None, None],
            ["Bob", "08:00\n12:00\n13:00\n16:00", None, "10:00\n11:00"],
            [None, None, None, None],
        ]
        df = self.assertTotals(self.post(make_xlsx(rows)), {"Alice": 930, "Bob": 480})
        self.assertEqual(df.loc["Grand Total (hr:min)"].iloc[0], "23h 30m")

    def test_shifted_rows_and_header_case(self):
        rows = [
            ["Monthly hours", None, None],
            [None, None, None],
            ["employee", " DAY 1 ", "day2"],
            ["Alice", "9:00 \n 17:00", None],
            ["Bob", "09.00\r\n17.00", "9:00 AM, 5:00 PM"],
            [None, None, None],
            ["  Carol  ", "09:00:00\n13:00:00", None],
        ]
        self.assertTotals(
            self.post(make_xlsx(rows)), {"Alice": 480, "Bob": 960, "Carol": 240}
        )

    def test_times_one_row_below_name(self):
        rows = [
            ["Name", "Day 1", "Day 2"],
            ["Alice", None, "09:00\n10:00"],
            [None, "09:00\n17:00", "11:00\n12:00"],  # Day 2 already filled -> ignored
        ]
        self.assertTotals(self.post(make_xlsx(rows)), {"Alice": 540})

    def test_duplicate_names_are_summed(self):
        rows = [
            ["Name", "Day 1"],
            ["Alice", "09:00\n10:00"],
            ["Alice", "11:00\n12:00"],
        ]
        self.assertTotals(self.post(make_xlsx(rows)), {"Alice": 120})

    def test_bad_time_text_does_not_crash(self):
        rows = [["Name", "Day 1", "Day 2"], ["Alice", "OFF", "09:00\n10:00"]]
        self.assertTotals(self.post(make_xlsx(rows)), {"Alice": 60})

    def test_no_day_headers_shows_error(self):
        response = self.post(make_xlsx([["Name", "Mon"], ["Alice", "09:00\n10:00"]]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("Day 1", response.context["error"])

    def test_not_an_excel_file_shows_error(self):
        upload = SimpleUploadedFile("x.xlsx", b"not excel at all")
        response = self.post(upload)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Could not read", response.context["error"])

    def test_download_csv_from_results_page(self):
        rows = [["Name", "Day 1"], ["Alice", "09:00\n10:00"]]
        csv_text = self.post(make_xlsx(rows)).context["csv_data"]
        response = self.client.post("/", {"download": "1", "csv_data": csv_text})
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response.content.decode(), csv_text)
