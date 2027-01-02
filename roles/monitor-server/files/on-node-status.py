#!/usr/bin/env python3
"""Erzeugt eine statische HTML-Übersicht des Opennet-Knotenstatus."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

API_URL = "https://api.opennet-initiative.de/api/v1/accesspoint/"
STATUSES = ("online", "offline", "flapping")
STATUS_TIE_PRIORITY = {"offline": 0, "flapping": 1, "online": 2}
STATUS_COLORS = {
    "online": "#b7e1cd",
    "offline": "#f4c7c3",
    "flapping": "#fff2cc",
}
# (URL-Vorlage, Bezeichnung, erlaubte Status). "Ping Graph" steht immer am Ende.
LINK_TARGETS: list[tuple[str, str, tuple[str, ...]]] = [
    ("https://docs.opennet-initiative.de/wiki/AP{x}.{y}", "Wiki", STATUSES),
    ("https://api.opennet-initiative.de/api/v1/accesspoint/{ip}", "API", STATUSES),
    (
        "https://monitor-internal.opennet-initiative.de/ap/AP{x}.{y}/index.html",
        "Munin",
        ("online",),
    ),
    ("https://map.opennet-initiative.de/?ip={ip}", "Map / Karte", ("online", "flapping")),
    (
        "https://ping.opennet-initiative.de/?target=Opennet-Access-Points-Online.{x}-{y}-aps-on",
        "Ping",
        ("online",),
    ),
    (
        "https://ping.opennet-initiative.de/?target=Opennet-Access-Points-Flapping.{x}-{y}-aps-on",
        "Ping",
        ("flapping",),
    ),
]
BERLIN = ZoneInfo("Europe/Berlin")
UTC_MIN = datetime.min.replace(tzinfo=timezone.utc)
OUTPUT_PATH = Path(__file__).resolve().with_name("opennet-status.html")
OPENNET_ID_PATTERN = re.compile(r"^(?P<x>\d+)\.(?P<y>\d+)$")


class GeneratorError(Exception):
    """Ein erwarteter Fehler beim Abruf oder bei der Verarbeitung."""


@dataclass(frozen=True)
class AccessPoint:
    opennet_id: str
    x: int
    y: int
    status: str
    last_seen: datetime | None

    @property
    def name(self) -> str:
        return f"AP{self.opennet_id}"

    @property
    def ip_address(self) -> str:
        return f"192.168.{self.x}.{self.y}"


Fetcher = Callable[[str], list[dict[str, Any]]]


def parse_opennet_id(value: object) -> tuple[str, int, int] | None:
    """Liefert normalisierte ID und numerische Bestandteile oder None."""
    if not isinstance(value, str):
        return None

    opennet_id = value.strip()
    match = OPENNET_ID_PATTERN.fullmatch(opennet_id)
    if match is None:
        return None

    try:
        return opennet_id, int(match.group("x")), int(match.group("y"))
    except ValueError:
        return None


def parse_last_seen(value: object) -> datetime | None:
    """Wandelt einen ISO-8601-Zeitstempel in eine aware UTC-Zeit um."""
    if not isinstance(value, str) or not value.strip():
        return None

    normalized = value.strip()
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _duplicate_key(access_point: AccessPoint) -> tuple[bool, datetime, int]:
    """Sortierschlüssel für die festgelegte Duplikatbehandlung."""
    return (
        access_point.last_seen is not None,
        access_point.last_seen or UTC_MIN,
        STATUS_TIE_PRIORITY[access_point.status],
    )


def process_sources(
    sources: Mapping[str, list[dict[str, Any]]],
) -> list[AccessPoint]:
    """Filtert APs, löst Duplikate auf und sortiert numerisch nach APx.y."""
    selected: dict[str, AccessPoint] = {}

    for status in STATUSES:
        if status not in sources:
            raise GeneratorError(f"Daten für Status '{status}' fehlen.")

        entries = sources[status]
        if not isinstance(entries, list):
            raise GeneratorError(
                f"Ungültige Daten für Status '{status}': JSON-Array erwartet."
            )

        for index, entry in enumerate(entries):
            if not isinstance(entry, Mapping):
                raise GeneratorError(
                    f"Ungültiger Eintrag {index} für Status '{status}': "
                    "JSON-Objekt erwartet."
                )

            parsed_id = parse_opennet_id(entry.get("opennet_id"))
            if parsed_id is None:
                continue

            opennet_id, x, y = parsed_id
            candidate = AccessPoint(
                opennet_id=opennet_id,
                x=x,
                y=y,
                status=status,
                last_seen=parse_last_seen(entry.get("lastseen_timestamp")),
            )
            current = selected.get(opennet_id)
            if current is None or _duplicate_key(candidate) > _duplicate_key(current):
                selected[opennet_id] = candidate

    return sorted(
        selected.values(),
        key=lambda access_point: (
            access_point.x,
            access_point.y,
            access_point.opennet_id,
        ),
    )


def fetch_status(status: str, timeout: float = 30.0) -> list[dict[str, Any]]:
    """Lädt und validiert die JSON-Liste eines Status."""
    if status not in STATUSES:
        raise ValueError(f"Unbekannter Status: {status}")

    url = f"{API_URL}?{urlencode({'format': 'json', 'status': status})}"
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "opennet-status-mvp/0.2",
        },
    )

    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except (URLError, HTTPException, TimeoutError, OSError) as error:
        raise GeneratorError(
            f"Abruf für Status '{status}' fehlgeschlagen: {error}"
        ) from error

    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise GeneratorError(
            f"Ungültiges JSON für Status '{status}': {error}"
        ) from error

    if not isinstance(data, list):
        raise GeneratorError(
            f"Ungültige Daten für Status '{status}': JSON-Array erwartet."
        )

    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise GeneratorError(
                f"Ungültiger Eintrag {index} für Status '{status}': "
                "JSON-Objekt erwartet."
            )

    return data


def format_absolute(value: datetime) -> str:
    """Formatiert einen Zeitpunkt in Europe/Berlin."""
    return value.astimezone(BERLIN).strftime("%d.%m.%Y, %H:%M")


def format_footer_timestamp(value: datetime) -> str:
    """Formatiert den Stand englisch, z. B. 'Fri 1 Jan 19:22:37 CET 2027'."""
    local = value.astimezone(BERLIN)
    return (
        f"{local:%a} {local.day} {local:%b} "
        f"{local:%H:%M:%S} {local:%Z} {local.year}"
    )


def format_utc_iso(value: datetime) -> str:
    """Formatiert einen Zeitpunkt für das HTML-datetime-Attribut."""
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def format_relative(value: datetime, now: datetime) -> str:
    """Formatiert einen relativen Abstand auf Deutsch."""
    seconds = (
        now.astimezone(timezone.utc) - value.astimezone(timezone.utc)
    ).total_seconds()
    future = seconds < 0
    amount = abs(seconds)

    if amount < 60:
        return "gerade eben"

    units = (
        (365 * 24 * 60 * 60, "Jahr", "Jahren"),
        (30 * 24 * 60 * 60, "Monat", "Monaten"),
        (24 * 60 * 60, "Tag", "Tagen"),
        (60 * 60, "Stunde", "Stunden"),
        (60, "Minute", "Minuten"),
    )
    for unit_seconds, singular, plural in units:
        if amount >= unit_seconds:
            amount_in_unit = int(amount // unit_seconds)
            unit = singular if amount_in_unit == 1 else plural
            text = f"{amount_in_unit} {unit}"
            return f"in {text}" if future else f"vor {text}"

    return "gerade eben"


RELATIVE_TIME_SCRIPT = """
(() => {
  const units = [
    [31536000, "Jahr", "Jahren"],
    [2592000, "Monat", "Monaten"],
    [86400, "Tag", "Tagen"],
    [3600, "Stunde", "Stunden"],
    [60, "Minute", "Minuten"]
  ];

  function formatRelative(date, now) {
    const seconds = (now.getTime() - date.getTime()) / 1000;
    const future = seconds < 0;
    const amount = Math.abs(seconds);

    if (amount < 60) return "gerade eben";

    for (const [unitSeconds, singular, plural] of units) {
      if (amount >= unitSeconds) {
        const value = Math.floor(amount / unitSeconds);
        const unit = value === 1 ? singular : plural;
        const text = `${value} ${unit}`;
        return future ? `in ${text}` : `vor ${text}`;
      }
    }

    return "gerade eben";
  }

  function updateRelativeTimes() {
    const now = new Date();

    document.querySelectorAll("time[data-last-seen]").forEach((element) => {
      const date = new Date(element.getAttribute("datetime"));
      const target = element.querySelector("[data-relative]");

      if (target && !Number.isNaN(date.getTime())) {
        target.textContent = `(${formatRelative(date, now)})`;
      }
    });
  }

  const table = document.querySelector("table");
  const tbody = table?.querySelector("tbody");
  const collator = new Intl.Collator("de", {
    numeric: true,
    sensitivity: "base"
  });
  const sortDirections = new Map();

  table?.querySelectorAll("th[data-sort-column]").forEach((header) => {
    function sortTable() {
      const column = Number(header.dataset.sortColumn);
      const ascending = sortDirections.get(column) !== true;
      sortDirections.clear();
      sortDirections.set(column, ascending);

      table.querySelectorAll("th[data-sort-column]").forEach((item) => {
        item.setAttribute("aria-sort", "none");
        const arrow = item.querySelector("[data-sort-arrow]");
        if (arrow) arrow.textContent = "↕";
      });

      header.setAttribute("aria-sort", ascending ? "ascending" : "descending");
      const arrow = header.querySelector("[data-sort-arrow]");
      if (arrow) arrow.textContent = ascending ? "↑" : "↓";

      const rows = Array.from(tbody.querySelectorAll("tr"));

      rows.sort((rowA, rowB) => {
        const cellA = rowA.cells[column];
        const cellB = rowB.cells[column];
        const timeA = cellA.querySelector("time[datetime]");
        const timeB = cellB.querySelector("time[datetime]");

        const valueA = timeA
          ? new Date(timeA.dateTime).getTime()
          : cellA.textContent.trim();
        const valueB = timeB
          ? new Date(timeB.dateTime).getTime()
          : cellB.textContent.trim();

        let comparison;
        if (typeof valueA === "number" && typeof valueB === "number") {
          comparison = valueA - valueB;
        } else {
          comparison = collator.compare(String(valueA), String(valueB));
        }

        return ascending ? comparison : -comparison;
      });

      rows.forEach((row) => tbody.appendChild(row));
    }

    header.addEventListener("click", sortTable);
    header.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        sortTable();
      }
    });
  });

  updateRelativeTimes();
  window.setInterval(updateRelativeTimes, 60000);
})();
""".strip()

def _render_name(access_point: AccessPoint) -> str:
    """Verlinkt den Knotennamen auf https://x.y.aps.on."""
    url = f"https://{access_point.x}.{access_point.y}.aps.on"
    return f'<a href="{html.escape(url, quote=True)}">{html.escape(access_point.name)}</a>'

def _render_last_seen(access_point: AccessPoint, now: datetime) -> str:
    if access_point.last_seen is None:
        return "ungültiger Zeitstempel"

    absolute = html.escape(format_absolute(access_point.last_seen))
    relative = html.escape(format_relative(access_point.last_seen, now))
    iso_value = format_utc_iso(access_point.last_seen)
    return (
        f'<time datetime="{iso_value}" data-last-seen>'
        f"{absolute} "
        f'<span data-relative>({relative})</span>'
        "</time>"
    )


def _render_links(access_point: AccessPoint) -> str:
    """Erzeugt die kommagetrennte Linkliste passend zum Status."""
    links = []
    for template, label, allowed_statuses in LINK_TARGETS:
        if access_point.status not in allowed_statuses:
            continue
        url = template.format(
            x=access_point.x,
            y=access_point.y,
            ip=access_point.ip_address,
        )
        links.append(
            f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>'
        )
    return ", ".join(links)


def render_html(access_points: list[AccessPoint], generated_at: datetime) -> str:
    """Rendert eine eigenständige HTML-Datei im schlichten Tabellenstil."""
    now = generated_at.astimezone(timezone.utc)
    rows = []

    for access_point in access_points:
        status = html.escape(access_point.status)
        color = STATUS_COLORS.get(access_point.status, "#ffffff")
        rows.append(
            "    <tr>"
            f"<td>{_render_name(access_point)}</td>"
            f'<td bgcolor="{color}">{status}</td>'
            f"<td>{_render_last_seen(access_point, now)}</td>"
            f"<td>{_render_links(access_point)}</td>"
            "</tr>"
        )

    if not rows:
        rows.append(
            '<tr><td colspan="4">No nodes found. / Keine Teilnehmer gefunden.</td></tr>'
        )

    generated_iso = format_utc_iso(now)
    generated_footer = html.escape(format_footer_timestamp(now))
    table_rows = "\n".join(rows)

    return f"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Opennet Node Status</title>
</head>
<body>
<h2>Opennet Node Status</h2>
<table border=1 cellspacing=0 cellpadding=2>
<thead>
<tr>
<th data-sort-column="0" tabindex="0" role="button" aria-sort="none">Node / Teiln. <span data-sort-arrow aria-hidden="true">↕</span></th>
<th data-sort-column="1" tabindex="0" role="button" aria-sort="none">Status <span data-sort-arrow aria-hidden="true">↕</span></th>
<th data-sort-column="2" tabindex="0" role="button" aria-sort="none">Last seen / Zuletzt gesehen <span data-sort-arrow aria-hidden="true">↕</span></th>
<th>Links</th>
</tr>
</thead>
<tbody>
{table_rows}
</tbody>
</table>
<footer>
<p>Last Update: <time datetime="{generated_iso}">{generated_footer}</time></p>
<p>Back to <a href="https://monitor.opennet-initiative.de">Opennet Monitor</a>.</p>
<img src="/Opennet_logo_quer.gif" alt="Opennet logo">
</footer>
<script>
{RELATIVE_TIME_SCRIPT}
</script>
</body>
</html>
"""


def write_text_atomic(path: Path, content: str) -> None:
    """Schreibt eine Datei atomar, ohne ein vorhandenes Ziel vorzeitig zu ändern."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())

        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def generate(
    output_path: Path = OUTPUT_PATH,
    *,
    fetcher: Fetcher = fetch_status,
    generated_at: datetime | None = None,
) -> int:
    """Führt den kompletten Generator-Lauf aus und liefert die AP-Anzahl."""
    now = generated_at or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("generated_at muss eine Zeitzone besitzen")
    now = now.astimezone(timezone.utc)

    sources = {status: fetcher(status) for status in STATUSES}
    access_points = process_sources(sources)
    document = render_html(access_points, now)
    write_text_atomic(Path(output_path), document)
    return len(access_points)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Erzeugt eine HTML-Übersicht des Opennet-Knotenstatus."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=OUTPUT_PATH,
        help=f"Exportdatei (Standard: {OUTPUT_PATH})",
    )
    args = parser.parse_args()

    try:
        count = generate(output_path=args.output)
    except (GeneratorError, OSError) as error:
        print(f"Fehler: {error}", file=sys.stderr)
        return 1

    print(f"{count} Teilnehmer nach {args.output} geschrieben.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
