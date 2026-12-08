import re, urllib.request, sys, io, zipfile
def ls(u):
    try:
        h = urllib.request.urlopen(u, timeout=60).read().decode("utf-8", "replace")
    except Exception as e:
        return [], str(e)
    return [x for x in re.findall(r'href="([^"]+)"', h) if not x.startswith("..")], h
def walk(u, tiefe, maxn=6):
    eintr, _ = ls(u)
    dirs = [e for e in eintr if e.endswith("/")]
    files = [e for e in eintr if not e.endswith("/")]
    print("  " * (6 - tiefe) + u.split("/v1/")[-1], f"[{len(dirs)} dirs, {len(files)} files]", " ".join(dirs[:12]), " ".join(files[:3]), (files[-1] if files else ""))
    if tiefe > 0:
        for d in dirs[:maxn]:
            walk(u + d, tiefe - 1, maxn=3)
for m in ["icon-d2", "icon-eu"]:
    walk(f"https://opendata.dwd.de/weather/nwp/v1/m/{m}/", 6)
D = "https://opendata.dwd.de/climate_environment/CDC/derived_germany/climate/hourly/duett/sunshine_duration/recent/"
print(urllib.request.urlopen(D + "sd_duett_Beschreibung_Stationen.txt").read().decode("latin-1")[:800])
z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(D + "stundenwerte_duett_SD_18000_akt.zip").read()))
print(z.namelist())
for n in z.namelist():
    if n.startswith("produkt"):
        t = z.read(n).decode("latin-1").splitlines(); print(t[:3], t[-3:], len(t))
