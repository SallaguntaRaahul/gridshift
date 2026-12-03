"""EIA-930 ingestion from the per-balancing-authority workbooks.

Why the workbook and not the six-month CSVs or API v2 (see ADR-001, revised):
the workbook is refreshed daily, needs no API key, and is the only bulk source
that carries EIA's own hourly CO2 estimates. The six-month CSVs contain the
generation mix but no CO2.

Each row is the hour *ending* at ``UTC time``. We keep that convention:
``ts_utc`` is the end of the hour.
"""

from __future__ import annotations

from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
import pandas as pd

from gridshift.logging import get_logger

log = get_logger(__name__)

LBS_PER_KWH_TO_KG_PER_MWH = 453.59237

# Workbook column -> our column. Fuel mix uses the EIA-adjusted (imputed where needed) values.
_COLUMNS: dict[str, str] = {
    "UTC time": "ts_utc",
    "Demand forecast": "demand_fcst_mwh",
    "Adjusted demand": "demand_mwh",
    "Adjusted net generation": "net_gen_mwh",
    "Imputed net generation": "_imputed_ng",
    "Positive Generation": "positive_gen_mwh",
    "CO2 Emissions Generated": "co2_tonnes",
    "CO2 Emissions Intensity for Generated Electricity": "eia_intensity_lbs_kwh",
    "Adjusted COL Gen": "gen_coal_mwh",
    "Adjusted NG Gen": "gen_gas_mwh",
    "Adjusted NUC Gen": "gen_nuclear_mwh",
    "Adjusted OIL Gen": "gen_oil_mwh",
    "Adjusted WAT Gen": "gen_hydro_mwh",
    "Adjusted SUN Gen": "gen_solar_mwh",
    "Adjusted WND Gen": "gen_wind_mwh",
    "Adjusted OTH Gen": "gen_other_mwh",
}

SHEET = "Published Hourly Data"


class WorkbookSchemaError(ValueError):
    """The workbook layout changed upstream; fail loudly rather than ingest garbage."""


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    downloaded: bool
    last_modified: pd.Timestamp | None


def download_workbook(
    ba: str, url_template: str, raw_dir: Path, timeout_s: float = 300.0
) -> DownloadResult:
    """Download ``{ba}.xlsx`` if the server copy is newer than ours (If-Modified-Since).

    Writes to a temp file and renames, so a failed download never corrupts the last good copy.
    """
    raw_dir.mkdir(parents=True, exist_ok=True)
    dest = raw_dir / f"{ba}.xlsx"
    headers: dict[str, str] = {"User-Agent": "gridshift/0.1 (open-source research tool)"}
    if dest.exists():
        mtime = pd.Timestamp(dest.stat().st_mtime, unit="s", tz="UTC")
        headers["If-Modified-Since"] = mtime.strftime("%a, %d %b %Y %H:%M:%S GMT")

    url = url_template.format(ba=ba)
    tmp = dest.with_suffix(".xlsx.part")
    with httpx.stream("GET", url, headers=headers, timeout=timeout_s, follow_redirects=True) as r:
        if r.status_code == 304:
            log.info("eia.workbook.not_modified", ba=ba)
            return DownloadResult(dest, False, None)
        r.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in r.iter_bytes(1 << 20):
                fh.write(chunk)
        lm_header = r.headers.get("Last-Modified")
    tmp.replace(dest)
    last_modified = pd.Timestamp(parsedate_to_datetime(lm_header)) if lm_header else None
    log.info("eia.workbook.downloaded", ba=ba, bytes=dest.stat().st_size, last_modified=str(last_modified))
    return DownloadResult(dest, True, last_modified)


def parse_workbook(path: Path, ba: str, start: str | None = None) -> pd.DataFrame:
    """Read the hourly sheet and return a normalized frame (see ``_COLUMNS``)."""
    raw = pd.read_excel(path, sheet_name=SHEET, engine="calamine")
    return normalize(raw, ba, start)


def normalize(raw: pd.DataFrame, ba: str, start: str | None = None) -> pd.DataFrame:
    missing = [c for c in _COLUMNS if c not in raw.columns]
    if missing:
        raise WorkbookSchemaError(f"{ba}: workbook missing columns {missing}")
    if "BA" in raw.columns and not (raw["BA"] == ba).all():
        raise WorkbookSchemaError(f"{ba}: workbook contains rows for other BAs")

    df = raw[list(_COLUMNS)].rename(columns=_COLUMNS)
    df["ts_utc"] = pd.to_datetime(df["ts_utc"]).dt.tz_localize("UTC")
    if start is not None:
        df = df[df["ts_utc"] >= pd.Timestamp(start, tz="UTC")]
    num_cols = [c for c in df.columns if c != "ts_utc"]
    df[num_cols] = df[num_cols].apply(pd.to_numeric, errors="coerce").astype("float64")
    df.insert(0, "ba", ba)
    return df.reset_index(drop=True)
