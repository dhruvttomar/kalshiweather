import asyncio, aiohttp
from datetime import date
from collections import defaultdict

CITIES = [
    ("San Antonio",  29.53, -98.47,  "America/Chicago"),
    ("Houston",      29.65, -95.28,  "America/Chicago"),
    ("Las Vegas",    36.08, -115.15, "America/Los_Angeles"),
    ("Atlanta",      33.64, -84.43,  "America/New_York"),
    ("Denver",       39.86, -104.67, "America/Denver"),
    ("Phoenix",      33.43, -112.01, "America/Phoenix"),
    ("Austin",       30.19, -97.67,  "America/Chicago"),
    ("Seattle",      47.45, -122.31, "America/Los_Angeles"),
    ("Miami",        25.80, -80.29,  "America/New_York"),
    ("Boston",       42.36, -71.01,  "America/New_York"),
    ("Dallas",       32.90, -97.04,  "America/Chicago"),
    ("Minneapolis",  44.88, -93.22,  "America/Chicago"),
    ("LA",           33.94, -118.41, "America/Los_Angeles"),
    ("San Francisco",37.62, -122.38, "America/Los_Angeles"),
    ("New Orleans",  29.99, -90.26,  "America/Chicago"),
    ("Oklahoma City",35.39, -97.60,  "America/Chicago"),
    ("Philadelphia", 39.87, -75.24,  "America/New_York"),
    ("Chicago",      41.98, -87.91,  "America/Chicago"),
    ("NYC",          40.64, -73.78,  "America/New_York"),
    ("Washington DC",38.85, -77.04,  "America/New_York"),
]

START = date(2021, 1, 1)
END   = date(2025, 12, 31)

async def fetch(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
        r.raise_for_status()
        return await r.json()

async def backtest_city(session, name, lat, lon, tz):
    data = await fetch(session, "https://archive-api.open-meteo.com/v1/archive", {
        "latitude": lat, "longitude": lon,
        "hourly": "temperature_2m",
        "temperature_unit": "fahrenheit",
        "timezone": tz,
        "start_date": START.isoformat(),
        "end_date": END.isoformat(),
    })
    times = data["hourly"]["time"]
    temps = data["hourly"]["temperature_2m"]

    daily = defaultdict(list)
    for t, v in zip(times, temps):
        if v is None:
            continue
        month = int(t[5:7])
        if month not in (5, 6, 7, 8):
            continue
        daily[t[:10]].append((int(t[11:13]), v))

    if not daily:
        return

    target_hours = [14, 15, 16, 17, 18, 19, 20]
    locked = {h: [] for h in target_hours}

    for dt, readings in daily.items():
        readings.sort()
        final_high = max(v for _, v in readings)
        for h in target_hours:
            so_far = max((v for hr, v in readings if hr <= h), default=None)
            if so_far is not None:
                locked[h].append(round(so_far) == round(final_high))

    n = len(daily)
    print(f"\n{name} ({n} days):")
    for h in target_hours:
        pct = sum(locked[h]) / len(locked[h]) * 100 if locked[h] else 0
        print(f"  {h}:00  {pct:5.1f}%")

async def main():
    async with aiohttp.ClientSession() as s:
        for name, lat, lon, tz in CITIES:
            await backtest_city(s, name, lat, lon, tz)

asyncio.run(main())
