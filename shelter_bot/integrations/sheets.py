import asyncio
import calendar
import time
from collections import defaultdict
from datetime import date, datetime
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

import gspread
from google.oauth2.service_account import Credentials
from gspread.exceptions import APIError
from gspread.utils import rowcol_to_a1

SCOPES = ("https://www.googleapis.com/auth/spreadsheets",)
COLORS = {
    "blank": {"red": 1, "green": 1, "blue": 1},
    "booked": {"red": 1.0, "green": 242 / 255, "blue": 204 / 255},
    "completed": {"red": 217 / 255, "green": 234 / 255, "blue": 211 / 255},
    "sector": {"red": 217 / 255, "green": 225 / 255, "blue": 242 / 255},
}


def _formula_separator(locale):
    separators = {"ru_RU": ";", "en_US": ","}
    try:
        return separators[locale]
    except KeyError:
        raise RuntimeError(
            "Локаль Google Sheets пока не поддерживается: доступны ru_RU и en_US; "
            "таблица не изменена"
        ) from None


def _localize_formula(formula, separator):
    if separator == ",":
        return formula
    output = []
    quote = None
    index = 0
    while index < len(formula):
        char = formula[index]
        if quote:
            output.append(char)
            if char == quote:
                if index + 1 < len(formula) and formula[index + 1] == quote:
                    output.append(formula[index + 1])
                    index += 1
                else:
                    quote = None
        elif char in {'"', "'"}:
            quote = char
            output.append(char)
        else:
            output.append(separator if char == "," else char)
        index += 1
    return "".join(output)


def _cell(value):
    return "" if value is None else str(value)


def build_projection(snapshot, today=None):
    today = today or datetime.now(ZoneInfo("Europe/Moscow")).date()
    dogs = sorted(snapshot["dogs"], key=lambda d: (str(d.get("sector", "")), d["id"]))
    volunteers = {v["id"]: v for v in snapshot["volunteers"]}
    bookings = snapshot["bookings"]
    completed_counts = defaultdict(int)
    monthly_counts = defaultdict(int)
    for booking in bookings:
        if booking["status"] == "COMPLETED":
            completed_counts[booking["volunteer_id"]] += 1
            walk_date = date.fromisoformat(str(booking["walk_date"]))
            if (walk_date.year, walk_date.month) == (today.year, today.month):
                monthly_counts[booking["volunteer_id"]] += 1
    result = {
        "Собаки": {
            "values": [
                ["ID", "Кличка", "Сектор", "Вольер", "Локация", "Последняя прогулка", "Статус"]
            ]
            + [
                [
                    _cell(d.get(k))
                    for k in (
                        "id",
                        "name",
                        "sector",
                        "enclosure",
                        "location_note",
                        "last_walk_date",
                        "status",
                    )
                ]
                for d in dogs
            ],
            "formulas": [],
            "colors": {},
        },
        "Волонтёры": {
            "values": [["ID", "MAX ID", "ФИО", "Статус", "Завершено прогулок", "За текущий месяц"]]
            + [
                [
                    _cell(v["id"]),
                    _cell(v["max_user_id"]),
                    _cell(v["full_name"]),
                    _cell(v["status"]),
                    completed_counts[v["id"]],
                    monthly_counts[v["id"]],
                ]
                for v in snapshot["volunteers"]
            ],
            "formulas": [],
            "colors": {},
        },
    }
    months = {(today.year, today.month)}
    bookings_by_day = {}
    for booking in bookings:
        walk_date = date.fromisoformat(str(booking["walk_date"]))
        months.add((walk_date.year, walk_date.month))
        if booking["status"] in {"BOOKED", "COMPLETED"}:
            bookings_by_day[booking["dog_id"], walk_date] = booking
    dogs_by_sector = defaultdict(list)
    for dog in dogs:
        dogs_by_sector[_cell(dog.get("sector"))].append(dog)
    for year, month in sorted(months):
        days = calendar.monthrange(year, month)[1]
        values = [
            ["Собака / сектор", *[f"{day:02d}.{month:02d}" for day in range(1, days + 1)], "Итого"]
        ]
        formulas, colors, totals, sector_rows = [], {}, [], []
        for sector, sector_dogs in dogs_by_sector.items():
            sector_rows.append(len(values))
            sector_title = sector if sector.casefold().startswith("сектор") else f"Сектор {sector}"
            values.append([sector_title, *[""] * (days + 1)])
            first_row = len(values) + 1
            for dog in sector_dogs:
                row = [_cell(dog["name"])] + [""] * (days + 1)
                row_index = len(values)
                for day in range(1, days + 1):
                    booking = bookings_by_day.get((dog["id"], date(year, month, day)))
                    if booking:
                        volunteer = volunteers.get(booking["volunteer_id"], {})
                        surname = (_cell(volunteer.get("full_name")).split() or ["Волонтёр"])[0]
                        surname = surname.replace("✓", "").strip() or "Волонтёр"
                        marker = "✓" if booking["status"] == "COMPLETED" else "(бронь)"
                        row[day] = f"{surname} {marker}"
                        colors[(row_index, day)] = booking["status"].lower()
                values.append(row)
                row_number = len(values)
                formulas.append(
                    {
                        "range": rowcol_to_a1(row_number, days + 2),
                        "values": [
                            [f'=COUNTIF(B{row_number}:{rowcol_to_a1(row_number, days + 1)},"*✓*")']
                        ],
                    }
                )
            last_row = len(values)
            values.append([f"Итого по сектору {sector}", *[""] * (days + 1)])
            total_row = len(values)
            totals.append(total_row)
            for col in range(2, days + 2):
                letter_first = rowcol_to_a1(first_row, col)
                letter_last = rowcol_to_a1(last_row, col)
                formulas.append(
                    {
                        "range": rowcol_to_a1(total_row, col),
                        "values": [[f'=COUNTIF({letter_first}:{letter_last},"*✓*")']],
                    }
                )
            formulas.append(
                {
                    "range": rowcol_to_a1(total_row, days + 2),
                    "values": [
                        [
                            (
                                f"=SUM({rowcol_to_a1(first_row, days + 2)}:"
                                f"{rowcol_to_a1(last_row, days + 2)})"
                            )
                        ]
                    ],
                }
            )
        values.append(["Всего прогулок", *[""] * (days + 1)])
        for col in range(2, days + 3):
            refs = ",".join(rowcol_to_a1(r, col) for r in totals)
            formulas.append(
                {
                    "range": rowcol_to_a1(len(values), col),
                    "values": [[f"=SUM({refs})" if refs else "=0"]],
                }
            )
        result[f"Календарь_{month:02d}_{year}"] = {
            "values": values,
            "formulas": formulas,
            "colors": colors,
            "sector_rows": sector_rows,
        }
    return result


class SheetsSync:
    def __init__(self, service, credentials_path: str, spreadsheet_id: str):
        self.service = service
        self.credentials_path = credentials_path
        self.spreadsheet_id = spreadsheet_id
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(
            self.credentials_path and self.spreadsheet_id and Path(self.credentials_path).is_file()
        )

    def _open_spreadsheet(self):
        credentials = Credentials.from_service_account_file(self.credentials_path, scopes=SCOPES)
        client = gspread.authorize(credentials)
        client.set_timeout((10, 30))
        return client.open_by_key(self.spreadsheet_id)

    @staticmethod
    def _retry(operation):
        for attempt in range(3):
            try:
                return operation()
            except APIError as exc:
                status = exc.response.status_code
                if (status != 429 and status < 500) or attempt == 2:
                    raise
                time.sleep(2**attempt)

    def _write(self, projection):
        book = self._retry(self._open_spreadsheet)
        metadata = self._retry(
            partial(book.fetch_sheet_metadata, params={"fields": "properties(locale)"})
        )
        locale = metadata.get("properties", {}).get("locale")
        if not isinstance(locale, str) or not locale:
            raise RuntimeError("Google Sheets не вернул локаль таблицы; запись отменена")
        separator = _formula_separator(locale)
        existing = {sheet.title: sheet for sheet in self._retry(book.worksheets)}
        for title, data in projection.items():
            rows, cols = len(data["values"]), len(data["values"][0])
            sheet = existing.get(title)
            if sheet is None:
                sheet = self._retry(partial(book.add_worksheet, title=title, rows=rows, cols=cols))
            if sheet.row_count < rows or sheet.col_count < cols:
                self._retry(
                    partial(
                        sheet.resize,
                        rows=max(rows, sheet.row_count),
                        cols=max(cols, sheet.col_count),
                    )
                )
            self._retry(
                partial(
                    book.batch_update,
                    {"requests": [{"unmergeCells": {"range": {"sheetId": sheet.id}}}]},
                )
            )
            self._retry(sheet.clear)
            self._retry(partial(sheet.update, data["values"], range_name="A1", raw=True))
            if data["formulas"]:
                formulas = [
                    {
                        **item,
                        "values": [
                            [_localize_formula(formula, separator) for formula in row]
                            for row in item["values"]
                        ],
                    }
                    for item in data["formulas"]
                ]
                self._retry(partial(sheet.batch_update, formulas, raw=False))
            requests = [
                {
                    "repeatCell": {
                        "range": {"sheetId": sheet.id},
                        "cell": {"userEnteredFormat": {"backgroundColor": COLORS["blank"]}},
                        "fields": "userEnteredFormat.backgroundColor",
                    }
                },
            ]
            for row in data.get("sector_rows", []):
                sector_range = {
                    "sheetId": sheet.id,
                    "startRowIndex": row,
                    "endRowIndex": row + 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": cols,
                }
                requests.append({"mergeCells": {"range": sector_range, "mergeType": "MERGE_ALL"}})
                requests.append(
                    {
                        "repeatCell": {
                            "range": sector_range,
                            "cell": {
                                "userEnteredFormat": {
                                    "backgroundColor": COLORS["sector"],
                                    "textFormat": {"bold": True},
                                }
                            },
                            "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.textFormat.bold",
                        }
                    }
                )
            for (row, col), status in data["colors"].items():
                requests.append(
                    {
                        "repeatCell": {
                            "range": {
                                "sheetId": sheet.id,
                                "startRowIndex": row,
                                "endRowIndex": row + 1,
                                "startColumnIndex": col,
                                "endColumnIndex": col + 1,
                            },
                            "cell": {"userEnteredFormat": {"backgroundColor": COLORS[status]}},
                            "fields": "userEnteredFormat.backgroundColor",
                        }
                    }
                )
            self._retry(partial(book.batch_update, {"requests": requests}))

    async def sync(self) -> None:
        if not self.configured:
            raise RuntimeError("Google Sheets не подключён: отсутствуют credentials или ID таблицы")
        async with self._lock:
            snapshot = await self.service.snapshot()
            task = asyncio.create_task(asyncio.to_thread(self._write, build_projection(snapshot)))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await asyncio.gather(task, return_exceptions=True)
                raise
