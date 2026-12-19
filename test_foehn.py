"""Vorübergehend (Johnny 19.12. freigegeben): welche Open-Meteo-Abfragen gehen für das Föhn-Signal (~15 Einheiten)."""
import json, urllib.request, urllib.error
P = "latitude=46.50,48.14&longitude=11.35,11.58"
T = [
 ("forecast 700hPa+msl past92", f"https://api.open-meteo.com/v1/forecast?{P}&hourly=pressure_msl,wind_speed_700hPa,wind_direction_700hPa,temperature_700hPa,wind_speed_850hPa&models=ecmwf_ifs&past_days=92&forecast_days=4"),
 ("previous 700hPa day1", f"https://previous-runs-api.open-meteo.com/v1/forecast?{P}&hourly=wind_speed_700hPa_previous_day1,temperature_700hPa_previous_day1&models=ecmwf_ifs&past_days=60&forecast_days=1"),
 ("previous msl day1-3", f"https://previous-runs-api.open-meteo.com/v1/forecast?{P}&hourly=pressure_msl_previous_day1,pressure_msl_previous_day3&models=ecmwf_ifs&past_days=60&forecast_days=1"),
 ("forecast rh950 ifs", f"https://api.open-meteo.com/v1/forecast?{P}&hourly=relative_humidity_950hPa&models=ecmwf_ifs&forecast_days=1"),
 ("forecast rh925 ifs", f"https://api.open-meteo.com/v1/forecast?{P}&hourly=relative_humidity_925hPa,geopotential_height_500hPa&models=ecmwf_ifs&forecast_days=1"),
 ("previous profil ifs", f"https://previous-runs-api.open-meteo.com/v1/forecast?{P}&hourly=temperature_850hPa_previous_day1,geopotential_height_850hPa_previous_day1&models=ecmwf_ifs&past_days=10&forecast_days=1"),
 ("previous profil icon_eu", f"https://previous-runs-api.open-meteo.com/v1/forecast?{P}&hourly=temperature_850hPa_previous_day1&models=icon_eu&past_days=10&forecast_days=1"),
 ("historical-forecast 700", f"https://historical-forecast-api.open-meteo.com/v1/forecast?{P}&hourly=pressure_msl,wind_speed_700hPa,wind_direction_700hPa&models=ecmwf_ifs&start_date=2026-09-20&end_date=2026-12-18"),
 ("previous 700 icon_eu", f"https://previous-runs-api.open-meteo.com/v1/forecast?{P}&hourly=wind_speed_700hPa_previous_day1&models=icon_eu&past_days=60&forecast_days=1"),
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
