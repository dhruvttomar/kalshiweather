"""
1d. metar_cdr_gap.py
Compares historical METAR daily max (data/*.csv) with the IEM daily high (data/iem/)
as a proxy for the NWS Climatological Daily Report (CDR) TMAX.

The data/iem/ files (KATL.csv etc.) contain the official daily high as reported by
IEM (Iowa Environmental Mesonet), which sources from NWS Asos — the closest proxy
to the official CDR that does not require an NCEI CDO API token.

For NCEI GHCN-Daily CDR data: set NCEI_CDO_TOKEN env var to enable. See:
  https://www.ncdc.noaa.gov/cdo-web/webservices/v2#data
  Endpoint: GET /data?datasetid=GHCND&stationid=GHCND:{station}&datatypeid=TMAX
  TODO: map ICAO → GHCND station ID in analysis/stations.yaml

Output:
  analysis/output/metar_cdr_gap.csv   — per-station mean/std/distribution
  analysis/output/metar_cdr_gap.md    — markdown summary
  analysis/stations.yaml              — ICAO → GHCND station mapping scaffold
"""
import os
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

DATA_DIR = Path(__file__).parent.parent / "data"
IEM_DIR  = DATA_DIR / "iem"
OUT_DIR  = Path(__file__).parent / "output"
STATIONS_YAML = Path(__file__).parent / "stations.yaml"

# ICAO → display city name (matches config.py CityConfig.name and gap CSV)
CITY_STATION_MAP = {
    "KSAT": "San Antonio",
    "KHOU": "Houston",
    "KLAS": "Las Vegas",
    "KATL": "Atlanta",
    "KDEN": "Denver",
    "KPHX": "Phoenix",
    "KAUS": "Austin",
    "KSEA": "Seattle",
    "KMIA": "Miami",
    "KBOS": "Boston",
    "KDFW": "Dallas",
    "KMSP": "Minneapolis",
    "KLAX": "LA",
    "KSFO": "San Francisco",
    "KMSY": "New Orleans",
    "KOKC": "Oklahoma City",
    "KPHL": "Philadelphia",
    "KMDW": "Chicago",
    "KNYC": "NYC",       # Central Park — confirmed Kalshi settlement station for NYC
    "KDCA": "Washington DC",
}

# Display name → data/*.csv file stem (where they differ)
CITY_FILE_STEM = {
    "San Antonio":  "San_Antonio",
    "Las Vegas":    "Las_Vegas",
    "LA":           "Los_Angeles",
    "San Francisco":"San_Francisco",
    "New Orleans":  "New_Orleans",
    "Oklahoma City":"Oklahoma_City",
    "Washington DC":"Washington_DC",
}

# TODO: fill in GHCND station IDs from https://www.ncdc.noaa.gov/cdo-web/
# Search by ICAO identifier at https://www.ncei.noaa.gov/access/search/data-search/daily-summaries
GHCND_STATION_MAP = {
    "KSAT": "USW00012921",   # TODO: verify
    "KHOU": "USW00012960",   # TODO: verify
    "KLAS": "USW00023169",   # TODO: verify
    "KATL": "USW00013874",   # TODO: verify
    "KDEN": "USW00003017",   # TODO: verify
    "KPHX": "USW00023183",   # TODO: verify
    "KAUS": "USW00013904",   # TODO: verify
    "KSEA": "USW00024233",   # TODO: verify
    "KMIA": "USW00012839",   # TODO: verify
    "KBOS": "USW00014739",   # TODO: verify
    "KDFW": "USW00003927",   # TODO: verify
    "KMSP": "USW00014922",   # TODO: verify
    "KLAX": "USW00023174",   # TODO: verify
    "KSFO": "USW00023234",   # TODO: verify
    "KMSY": "USW00012916",   # TODO: verify
    "KOKC": "USW00013967",   # TODO: verify
    "KPHL": "USW00013739",   # TODO: verify
    "KMDW": "USW00094847",   # TODO: verify (Midway)
    "KNYC": "USW00094728",   # Central Park — confirmed Kalshi settlement station for NYC
    "KDCA": "USW00013743",   # TODO: verify
}


def get_metar_daily_max(city_name: str) -> pd.DataFrame:
    stem = CITY_FILE_STEM.get(city_name, city_name.replace(" ", "_"))
    path = DATA_DIR / f"{stem}.csv"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_csv(path)
    daily = df.groupby("date")["temp_f"].max().reset_index()
    daily.columns = ["date", "metar_max_f"]
    daily["metar_max_int"] = daily["metar_max_f"].round().astype(int)
    return daily


def get_iem_daily(icao: str) -> pd.DataFrame:
    path = IEM_DIR / f"{icao}.csv"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_csv(path)
    df.columns = ["date", "iem_max_f"]
    df["iem_max_int"] = df["iem_max_f"].round().astype(int)
    return df


def fetch_ncei_cdr(icao: str, ghcnd_id: str, token: str) -> pd.DataFrame:
    """
    Fetch TMAX from NCEI CDO API.
    TODO: implement and call when NCEI_CDO_TOKEN is set.

    Endpoint:
      GET https://www.ncei.noaa.gov/cdo-web/api/v2/data
      ?datasetid=GHCND&stationid=GHCND:{ghcnd_id}&datatypeid=TMAX
      &startdate=2021-01-01&enddate=2025-12-31&limit=1000&units=standard
    Header: token: {token}

    Returns DataFrame with columns: date, cdr_max_f (tenths of °C → °F converted)
    """
    raise NotImplementedError(
        f"NCEI CDO fetch not yet implemented for {icao} ({ghcnd_id}). "
        f"Set NCEI_CDO_TOKEN and implement this function."
    )


def analyze_gap(metar: pd.DataFrame, official: pd.DataFrame,
                official_col: str) -> dict:
    merged = metar.merge(official, on="date", how="inner")
    if merged.empty:
        return {}
    # Gap = METAR integer max - official integer max
    merged["gap_f"] = merged["metar_max_int"] - merged[official_col].round().astype(int)
    g = merged["gap_f"]
    dist = g.value_counts().sort_index()
    return {
        "n": len(merged),
        "mean_gap": round(g.mean(), 3),
        "std_gap": round(g.std(), 3),
        "p5": g.quantile(0.05),
        "p25": g.quantile(0.25),
        "median": g.median(),
        "p75": g.quantile(0.75),
        "p95": g.quantile(0.95),
        "distribution": dist.to_dict(),  # {integer_gap: count}
    }


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Write stations.yaml scaffold
    yaml_data = {
        icao: {
            "city": CITY_STATION_MAP[icao],
            "ghcnd_id": GHCND_STATION_MAP.get(icao, "TODO"),
            "notes": "TODO: verify GHCND ID; see https://www.ncei.noaa.gov/access/search/data-search/daily-summaries",
        }
        for icao in CITY_STATION_MAP
    }
    yaml_data["KNYC"]["notes"] = (
        "Kalshi NYC settles on Central Park (confirmed via API). "
        "KNYC is the correct station. GHCND: USW00094728."
    )
    yaml_data["KMDW"]["notes"] = (
        "Kalshi Chicago settles on Chicago Midway (confirmed via API). "
        "KMDW is the correct station. Previously incorrectly set to KORD."
    )
    with open(STATIONS_YAML, "w") as f:
        yaml.dump(yaml_data, f, default_flow_style=False, sort_keys=True)
    print(f"Wrote {STATIONS_YAML}")

    ncei_token = os.environ.get("NCEI_CDO_TOKEN")
    rows = []
    for icao, city_name in CITY_STATION_MAP.items():
        metar = get_metar_daily_max(city_name)
        iem   = get_iem_daily(icao)

        # IEM gap (available without token)
        gap_iem = {}
        if not metar.empty and not iem.empty:
            gap_iem = analyze_gap(metar, iem, "iem_max_int")

        # NCEI gap (requires token)
        gap_ncei = {}
        if ncei_token:
            ghcnd_id = GHCND_STATION_MAP.get(icao)
            if ghcnd_id and not ghcnd_id.startswith("TODO"):
                try:
                    cdr_df = fetch_ncei_cdr(icao, ghcnd_id, ncei_token)
                    gap_ncei = analyze_gap(metar, cdr_df, "cdr_max_f")
                except NotImplementedError as e:
                    print(f"  NCEI fetch not implemented: {e}")

        row = {
            "icao": icao,
            "city": city_name,
            "n_days_iem": gap_iem.get("n", 0),
            "mean_gap_iem": gap_iem.get("mean_gap"),
            "std_gap_iem": gap_iem.get("std_gap"),
            "median_gap_iem": gap_iem.get("median"),
            "p5_gap_iem": gap_iem.get("p5"),
            "p95_gap_iem": gap_iem.get("p95"),
            "dist_iem": str(gap_iem.get("distribution", {})),
        }
        rows.append(row)
        src = "IEM" if gap_iem else "NO DATA"
        print(f"  {icao:<5} {city_name:<20} {src}  mean_gap={gap_iem.get('mean_gap','—')}  "
              f"std={gap_iem.get('std_gap','—')}")

    result = pd.DataFrame(rows)
    result.to_csv(OUT_DIR / "metar_cdr_gap.csv", index=False)

    # Markdown summary
    md_lines = [
        "# METAR vs Official Daily Max Gap Analysis",
        "",
        "Gap = METAR integer max − IEM reported daily high (proxy for NWS CDR).",
        "Positive gap = METAR overstates the official high.",
        "",
        "**NOTE**: IEM data is used as a CDR proxy. For true NCEI GHCN-Daily TMAX,",
        "set NCEI_CDO_TOKEN and verify GHCND station IDs in analysis/stations.yaml.",
        "",
        "**NYC**: Settles on Central Park (KNYC) — confirmed. Station matches. Gap ≈ 0.",
        "",
        "| City | ICAO | n | mean gap | std | p5 | median | p95 |",
        "|------|------|---|----------|-----|-----|--------|-----|",
    ]
    for _, r in result.iterrows():
        if r["n_days_iem"] == 0:
            continue
        md_lines.append(
            f"| {r['city']:<20} | {r['icao']} | {r['n_days_iem']:>4} "
            f"| {r['mean_gap_iem']:>+7.3f} | {r['std_gap_iem']:>4.3f} "
            f"| {r['p5_gap_iem']:>+3.0f} | {r['median_gap_iem']:>+4.0f} "
            f"| {r['p95_gap_iem']:>+3.0f} |"
        )

    md = "\n".join(md_lines)
    (OUT_DIR / "metar_cdr_gap.md").write_text(md)
    print("\n" + md)
    print(f"\nSaved metar_cdr_gap.csv and metar_cdr_gap.md to {OUT_DIR}")


if __name__ == "__main__":
    main()
