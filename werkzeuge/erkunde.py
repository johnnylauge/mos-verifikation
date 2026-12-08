import re, urllib.request, os
import eccodes
def ls(u):
    h = urllib.request.urlopen(u, timeout=60).read().decode("utf-8", "replace")
    return [x for x in re.findall(r'href="([^"]+)"', h) if not x.startswith("..")]
for m in ["icon-d2", "icon-eu"]:
    B = f"https://opendata.dwd.de/weather/nwp/v1/m/{m}/p/"
    ps = [p.strip("/") for p in ls(B)]
    print(m, "PARAMS:", " ".join(ps))
    for p in ["T_2M", "TMAX_2M", "TOT_PREC", "VMAX_10M", "DURSUN", "HSURF"]:
        if p not in ps:
            print("  fehlt", p); continue
        runs = ls(B + p + "/r/")
        print(" ", p, "runs:", runs[0], "...", runs[-1])
        r = [x for x in runs if "T06" in x][-1]
        files = ls(B + p + "/r/" + r + "s/")
        print("   06er Lauf", r, len(files), files[:2], files[-1])
        if p in ("T_2M", "HSURF"):
            f = files[min(24, len(files)-1)]
            data = urllib.request.urlopen(B + p + "/r/" + r + "s/" + f).read()
            open("/tmp/x.grib2", "wb").write(data)
            with open("/tmp/x.grib2", "rb") as fh:
                n = 0
                while True:
                    g = eccodes.codes_grib_new_from_file(fh)
                    if g is None: break
                    n += 1
                    if n == 1:
                        keys = {}
                        for k in ["gridType", "Ni", "Nj", "numberOfValues", "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees", "latitudeOfLastGridPointInDegrees", "longitudeOfLastGridPointInDegrees", "iDirectionIncrementInDegrees", "jDirectionIncrementInDegrees", "shortName", "stepRange", "stepType", "units", "dataDate", "dataTime"]:
                            try: keys[k] = eccodes.codes_get(g, k)
                            except Exception as e: keys[k] = "-"
                        print("   GRIB", f, len(data), "bytes", keys)
                    eccodes.codes_release(g)
                print("   messages:", n)
