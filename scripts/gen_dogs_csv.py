#!/usr/bin/env python3
"""Конвертирует справочник собак из xlsx в seed/dogs.csv (только стандартная библиотека).

Использование:
    python scripts/gen_dogs_csv.py <входной.xlsx> [выход.csv]

Маппинг (лист «Животные»):
    A Приют + B Сектор -> sector
    C Вольер            -> enclosure
    D Кличка            -> name
    E Примечание        -> location_note

Сектор «Нет сектора» преобразуется в название приюта, зона остаётся в enclosure.
Дубли имён дедуплицируются суффиксом из примечания (первое слово) или вольера.
"""

import argparse
import csv
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter

NS = {"a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def read_rows(path):
    z = zipfile.ZipFile(path)
    sst = ET.fromstring(z.read("xl/sharedStrings.xml"))
    shared = ["".join(t.text or "" for t in si.findall("a:t", NS)) for si in sst.findall("a:si", NS)]
    sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.findall(".//a:row", NS):
        cells = {}
        for c in row.findall("a:c", NS):
            ref = c.get("r")
            t = c.get("t")
            v = c.find("a:v", NS)
            val = v.text if v is not None else ""
            if t == "s" and val != "":
                val = shared[int(val)]
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.findall(".//a:t", NS))
            col = "".join(ch for ch in ref if ch.isalpha())
            cells[col] = val
        rows.append(cells)
    return rows


def first_token(s):
    for part in re.split(r"[,\s]+", s or ""):
        token = part.strip(" .,;:!?").strip()
        if token:
            return token
    return ""


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xlsx", help="входной xlsx-файл")
    parser.add_argument("output", nargs="?", default="seed/dogs.csv", help="выходной CSV")
    args = parser.parse_args(argv)

    rows = read_rows(args.xlsx)
    if not rows or (rows[0].get("D") or "") != "Кличка собаки":
        print("Ошибка: неожиданная структура файла.", file=sys.stderr)
        return 1

    records = []
    for r in rows[1:]:
        name = (r.get("D") or "").strip()
        if not name:
            continue
        records.append({
            "shelter": (r.get("A") or "").strip(),
            "sector": (r.get("B") or "").strip(),
            "enclosure": (r.get("C") or "").strip(),
            "name": name,
            "note": (r.get("E") or "").strip(),
            "kind": "CAT" if name == "Котики" else "DOG",
        })

    for r in records:
        if r["sector"] == "Нет сектора":
            r["sector"] = r["shelter"]
        else:
            r["sector"] = f"{r['shelter']} · {r['sector']}"

    counts = Counter(r["name"] for r in records)
    taken = set()
    for r in records:
        if counts[r["name"]] > 1:
            suffix = first_token(r["note"]) or r["enclosure"]
            r["name"] = f"{r['name']} ({suffix})"
            base = r["name"]
            i = 2
            while r["name"] in taken:
                r["name"] = f"{base} {i}"
                i += 1
        taken.add(r["name"])

    with open(args.output, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["name", "sector", "enclosure", "location_note", "kind", "birth_year", "vk_album_url"])
        for r in records:
            w.writerow([r["name"], r["sector"], r["enclosure"], r["note"], r["kind"], "", ""])

    print("Записано собак: %d в %s" % (len(records), args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
