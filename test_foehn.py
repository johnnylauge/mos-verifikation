"""Vorübergehend (Johnny 19.12. freigegeben): welche Open-Meteo-Abfragen gehen für das Föhn-Signal (~15 Einheiten)."""
import json, urllib.request, urllib.error
P = "latitude=46.50,48.14&longitude=11.35,11.58"
T = [
 ("fc ifs025 700/850/925 past92", f"https://api.open-meteo.com/v1/forecast?{P}&hourly=wind_speed_700hPa,wind_direction_700hPa,temperature_700hPa,wind_speed_850hPa,relative_humidity_925hPa,geopotential_height_500hPa&models=ecmwf_ifs025&past_days=92&forecast_days=4"),
 ("fc icon_eu 700 past92", f"https://api.open-meteo.com/v1/forecast?{P}&hourly=wind_speed_700hPa,temperature_700hPa,temperature_850hPa&models=icon_eu&past_days=92&forecast_days=4"),
 ("fc gfs 700 past92", f"https://api.open-meteo.com/v1/forecast?{P}&hourly=wind_speed_700hPa,temperature_700hPa&models=gfs_global&past_days=92&forecast_days=4"),
 ("hist ifs025 700", f"https://historical-forecast-api.open-meteo.com/v1/forecast?{P}&hourly=wind_speed_700hPa,temperature_850hPa&models=ecmwf_ifs025&start_date=2026-09-20&end_date=2026-12-18"),
 ("fc ifs 2m (Kontrolle)", f"https://api.open-meteo.com/v1/forecast?{P}&hourly=temperature_2m&models=ecmwf_ifs&forecast_days=1"),
]
for name, url in T:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"}), timeout=90) as r:
            a = json.loads(r.read())
        a = a if isinstance(a, list) else [a]
        h = a[0].get("hourly", {})
        zus = {k: f"{sum(v is not None for v in vs)}/{len(vs)} erster={next((t for t, v in zip(h['time'], vs) if v is not None), None)}" for k, vs in h.items() if k != "time"}
        print("OK  ", name, json.dumps(zus))
    except urllib.error.HTTPError as e:
        print("FEHL", name, e.code, e.read()[:300])
    except Exception as e:
        print("FEHL", name, e)
