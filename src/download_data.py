import json
import os
import requests

DATA_DIR = r"D:\antigravity\guangzhou-rent-radar\data"
os.makedirs(DATA_DIR, exist_ok=True)

# 1. Download Guangzhou Districts GeoJSON
geojson_url = "https://raw.githubusercontent.com/longwosion/geojson-map-china/master/geometryCouties/440100.json"
r = requests.get(geojson_url, timeout=25)
r.raise_for_status()
gj = json.loads(r.content.decode("utf-8-sig"))
geojson_path = os.path.join(DATA_DIR, "guangzhou_districts.geojson")
with open(geojson_path, "w", encoding="utf-8") as f:
    json.dump(gj, f, ensure_ascii=False)
names = [feat["properties"].get("name") for feat in gj.get("features", [])]
print(f"[OK] Saved Guangzhou GeoJSON ({len(names)} districts): {names}")

# 2. Download real Guangzhou Lianjia Rental Dataset (11,128 rows, May-June 2020)
houses_url = "https://raw.githubusercontent.com/Explorer-Ken/Lianjia-scraping/master/houses.csv"
r_h = requests.get(houses_url, timeout=30)
r_h.raise_for_status()
houses_path = os.path.join(DATA_DIR, "guangzhou_rent_raw.csv")
with open(houses_path, "wb") as f:
    f.write(r_h.content)
print(f"[OK] Saved guangzhou_rent_raw.csv ({len(r_h.content):,} bytes)")

# 3. Download Guangzhou Metro stations CSV (274 station-line entries)
metro_url = "https://raw.githubusercontent.com/Explorer-Ken/Lianjia-scraping/master/metro.csv"
r_m = requests.get(metro_url, timeout=25)
r_m.raise_for_status()
metro_path = os.path.join(DATA_DIR, "guangzhou_metro_lianjia.csv")
with open(metro_path, "wb") as f:
    f.write(r_m.content)
print(f"[OK] Saved guangzhou_metro_lianjia.csv ({len(r_m.content):,} bytes)")

# Verify OSM metro json exists
osm_metro_path = os.path.join(DATA_DIR, "guangzhou_metro_stations.json")
if os.path.exists(osm_metro_path):
    with open(osm_metro_path, "r", encoding="utf-8") as f:
        osm_metro = json.load(f)
    print(f"[OK] Verified guangzhou_metro_stations.json ({len(osm_metro)} OSM stations)")
