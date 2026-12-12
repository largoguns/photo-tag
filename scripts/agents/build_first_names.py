"""Build catalog/data/first_names_es.csv from the INE first-name spreadsheets.

Usage:
    python scripts/agents/build_first_names.py nombres_por_edad_media.xlsx [más.xlsx…]

Source: INE, «Nombres de los residentes en España» (https://www.ine.es/dyngs/INEbase/es/
operacion.htm?c=Estadistica_C&cid=1254736177009), the spreadsheet with the sheets
«Hombres» and «Mujeres» (name, frequency, mean age; only names held by 20 or more).
The sex of each sheet comes from its name. Compound names count for their first word
(«MARIA JOSE» → «maria»), as `catalog/services/person_sex.py` looks names up.

Writes `name,female,male` (lower case, without accents, «ñ» kept), sorted by name. Only the
standard library: the .xlsx is read as zip + XML.
"""

import csv
import sys
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
OUT = Path(__file__).resolve().parents[2] / "catalog" / "data" / "first_names_es.csv"
SEXES = {"hombres": "male", "mujeres": "female"}
HEADER = (
    "# Nombres de pila por sexo (primera palabra), a partir de «Nombres de los residentes en"
    " España», Instituto Nacional de Estadística (INE), https://www.ine.es. Nombres con"
    " frecuencia 20 o más. Generado con scripts/agents/build_first_names.py."
)


def name_key(text):
    """«María José» → «maria jose»: lower case, without accents but with «ñ» («Toñi» is not
    «Toni»), as `person_sex.name_key`."""
    text = unicodedata.normalize("NFKD", text.strip().lower().replace("ñ", "\0"))
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("\0", "ñ")
    return " ".join(text.split())


def _shared_strings(book):
    if "xl/sharedStrings.xml" not in book.namelist():
        return []
    root = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
    return ["".join(t.text or "" for t in si.iter(f"{NS}t")) for si in root.iter(f"{NS}si")]


def _sheets(book):
    """(sheet name, path inside the zip) of every sheet."""
    workbook = ElementTree.fromstring(book.read("xl/workbook.xml"))
    rels = ElementTree.fromstring(book.read("xl/_rels/workbook.xml.rels"))
    targets = {rel.get("Id"): rel.get("Target") for rel in rels}
    for sheet in workbook.iter(f"{NS}sheet"):
        target = targets[sheet.get(f"{REL_NS}id")].lstrip("/")
        yield sheet.get("name"), target if target.startswith("xl/") else f"xl/{target}"


def _rows(book, path, strings):
    """Cell values of each row, by column letter."""
    root = ElementTree.fromstring(book.read(path))
    for row in root.iter(f"{NS}row"):
        values = {}
        for cell in row.iter(f"{NS}c"):
            column = "".join(ch for ch in cell.get("r", "") if ch.isalpha())
            value = cell.find(f"{NS}v")
            if value is None:
                inline = cell.find(f"{NS}is")
                text = "".join(t.text or "" for t in inline.iter(f"{NS}t")) if inline else ""
            elif cell.get("t") == "s":
                text = strings[int(value.text)]
            else:
                text = value.text or ""
            values[column] = text
        yield values


def read(paths):
    counts = {"female": Counter(), "male": Counter()}
    for path in paths:
        with zipfile.ZipFile(path) as book:
            strings = _shared_strings(book)
            for sheet, inner in _sheets(book):
                sex = SEXES.get(name_key(sheet))
                if not sex:
                    continue
                for values in _rows(book, inner, strings):
                    name, frequency = values.get("B", ""), values.get("C", "")
                    try:
                        frequency = int(float(frequency))
                    except ValueError:
                        continue  # titles and headers
                    first = name_key(name).split(" ")[0] if name.strip() else ""
                    if first and frequency >= 20:
                        counts[sex][first] += frequency
    return counts


def main(paths):
    counts = read(paths)
    names = sorted(set(counts["female"]) | set(counts["male"]))
    if not names:
        sys.exit("No names found: are these the INE spreadsheets (sheets Hombres, Mujeres)?")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as out:
        out.write(HEADER + "\n")
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["name", "female", "male"])
        for name in names:
            writer.writerow([name, counts["female"][name], counts["male"][name]])
    print(f"{len(names)} names → {OUT} ({OUT.stat().st_size // 1024} KiB)")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
