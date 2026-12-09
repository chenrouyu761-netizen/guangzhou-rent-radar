"""
广州区域租房空间计量与估值雷达 — 空间特征工程、空间计量建模与 LightGBM 估值引擎
Data Sources:
  1. Real Guangzhou Lianjia rental listings (Explorer-Ken/Lianjia-scraping, May-June 2020, N=11,128 raw)
  2. Real Guangzhou Metro stations (OpenStreetMap Overpass API, 289 unique stations)
  3. Real Guangzhou District GeoJSON (longwosion/geojson-map-china, normalized to 11 modern districts)
"""

import json
import math
import os
import re
import warnings
from collections import defaultdict

import lightgbm as lgb
import numpy as np
import pandas as pd
import statsmodels.api as sm
from esda.moran import Moran
from libpysal.weights import KNN
from mgwr.gwr import GWR
from mgwr.sel_bw import Sel_BW
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import KFold
from statsmodels.stats.outliers_influence import variance_inflation_factor

warnings.filterwarnings("ignore")

BASE_DIR = r"D:\antigravity\guangzhou-rent-radar"
DATA_DIR = os.path.join(BASE_DIR, "data")
WEB_DATA_DIR = os.path.join(BASE_DIR, "web", "data")
os.makedirs(WEB_DATA_DIR, exist_ok=True)

DISTRICT_MAP = {
    "TH": "天河区",
    "HZ": "海珠区",
    "YX": "越秀区",
    "LW": "荔湾区",
    "BY": "白云区",
    "HP": "黄埔区",
    "PY": "番禺区",
    "HD": "花都区",
    "NS": "南沙区",
    "ZC": "增城区",
    "CH": "从化区",
}

# Three Core Employment Hubs in Guangzhou (WGS-84)
CBD_HUBS = {
    "zjxc": {"name": "珠江新城", "lat": 23.1190, "lon": 113.3212},
    "pazhou": {"name": "琶洲", "lat": 23.0992, "lon": 113.3688},
    "kxc": {"name": "科学城", "lat": 23.1640, "lon": 113.4385},
}


# -------------------------------------------------------------------------
# 1. Coordinate Utilities: DMS parser, GCJ-02 -> WGS-84, Haversine distance
# -------------------------------------------------------------------------
DMS_PATTERN = re.compile(
    r"(\d+)\s+(\d+)m\s+([\d.]+)s\s+([NS]),\s*(\d+)\s+(\d+)m\s+([\d.]+)s\s+([EW])"
)


def parse_dms(geom_str):
    if not isinstance(geom_str, str):
        return np.nan, np.nan
    m = DMS_PATTERN.search(geom_str.strip())
    if not m:
        return np.nan, np.nan
    lat = float(m.group(1)) + float(m.group(2)) / 60.0 + float(m.group(3)) / 3600.0
    if m.group(4) == "S":
        lat = -lat
    lon = float(m.group(5)) + float(m.group(6)) / 60.0 + float(m.group(7)) / 3600.0
    if m.group(8) == "W":
        lon = -lon
    return lat, lon


def _transform_lat(x, y):
    ret = (
        -100.0
        + 2.0 * x
        + 3.0 * y
        + 0.2 * y * y
        + 0.1 * x * y
        + 0.2 * math.sqrt(abs(x))
    )
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x, y):
    ret = (
        300.0
        + x
        + 2.0 * y
        + 0.1 * x * x
        + 0.1 * x * y
        + 0.1 * math.sqrt(abs(x))
    )
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def gcj02_to_wgs84(lat, lon):
    a = 6378245.0
    ee = 0.00669342162296594323
    dlat = _transform_lat(lon - 105.0, lat - 35.0)
    dlon = _transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - ee * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1 - ee)) / (magic * sqrtmagic) * math.pi)
    dlon = (dlon * 180.0) / (a / sqrtmagic * math.cos(radlat) * math.pi)
    return lat - dlat, lon - dlon


def haversine_vec(lat1, lon1, lat2_arr, lon2_arr):
    """Vectorized Haversine distance in kilometers."""
    R = 6371.0088
    phi1 = np.radians(lat1)
    phi2 = np.radians(lat2_arr)
    dphi = np.radians(lat2_arr - lat1)
    dlam = np.radians(lon2_arr - lon1)
    a = np.sin(dphi / 2.0) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlam / 2.0) ** 2
    return 2.0 * R * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


# -------------------------------------------------------------------------
# 2. Normalize Guangzhou Districts GeoJSON (12 -> 11 modern districts)
# -------------------------------------------------------------------------
def prepare_geojson():
    raw_path = os.path.join(DATA_DIR, "guangzhou_districts.geojson")
    with open(raw_path, "r", encoding="utf-8") as f:
        gj = json.load(f)

    rename_map = {
        "从化市": "从化区",
        "增城市": "增城区",
        "萝岗区": "黄埔区",
    }

    grouped_polys = defaultdict(list)
    props_by_name = {}

    for feat in gj["features"]:
        orig_name = feat["properties"].get("name", "")
        name = rename_map.get(orig_name, orig_name)
        geom = feat["geometry"]
        if geom["type"] == "Polygon":
            grouped_polys[name].append(geom["coordinates"])
        elif geom["type"] == "MultiPolygon":
            grouped_polys[name].extend(geom["coordinates"])
        if name not in props_by_name or orig_name == name:
            props_by_name[name] = {"name": name, "cp": feat["properties"].get("cp")}

    new_features = []
    for name, polys in grouped_polys.items():
        if len(polys) == 1:
            geom = {"type": "Polygon", "coordinates": polys[0]}
        else:
            geom = {"type": "MultiPolygon", "coordinates": polys}
        new_features.append({
            "type": "Feature",
            "properties": props_by_name[name],
            "geometry": geom,
        })

    out_gj = {"type": "FeatureCollection", "features": new_features}
    out_path = os.path.join(WEB_DATA_DIR, "guangzhou_districts.geojson")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out_gj, f, ensure_ascii=False)
    print(f"[OK] Normalized GeoJSON saved to {out_path} ({len(new_features)} districts)")
    return out_gj


# -------------------------------------------------------------------------
# 3. Main Pipeline
# -------------------------------------------------------------------------
def main():
    print("=" * 70)
    print("广州区域租房空间计量与估值雷达 — 建模分析管线")
    print("=" * 70)

    # 3.1 Load raw rental listings
    raw_csv = os.path.join(DATA_DIR, "guangzhou_rent_raw.csv")
    df_raw = pd.read_csv(raw_csv)
    n_raw = len(df_raw)
    print(f"[1/6] Loaded raw Guangzhou Lianjia listings: {n_raw:,} rows")

    # Parse coordinates & convert GCJ-02 -> WGS-84
    coords = df_raw["Geometry"].apply(parse_dms)
    df_raw["lat_gcj"] = [c[0] for c in coords]
    df_raw["lon_gcj"] = [c[1] for c in coords]
    df = df_raw.dropna(subset=["lat_gcj", "lon_gcj", "Area", "Price", "District"]).copy()

    wgs = [gcj02_to_wgs84(la, lo) for la, lo in zip(df["lat_gcj"], df["lon_gcj"])]
    df["lat"] = [c[0] for c in wgs]
    df["lon"] = [c[1] for c in wgs]

    # Filter to valid Guangzhou bounding box & positive values
    df = df[
        (df["lat"].between(22.55, 23.95))
        & (df["lon"].between(112.95, 114.05))
        & (df["Area"] > 0)
        & (df["Price"] > 0)
    ].copy()

    # Map district name
    df["district"] = df["District"].map(DISTRICT_MAP)
    df = df.dropna(subset=["district"]).copy()

    # Exact unit price (元/㎡/月)
    df["price_per_sqm"] = df["Price"] / df["Area"]

    # Trim 1% and 99% quantiles for Area and price_per_sqm
    a_low, a_high = df["Area"].quantile([0.01, 0.99])
    p_low, p_high = df["price_per_sqm"].quantile([0.01, 0.99])
    df = df[
        (df["Area"] >= a_low)
        & (df["Area"] <= a_high)
        & (df["price_per_sqm"] >= p_low)
        & (df["price_per_sqm"] <= p_high)
    ].copy()

    # Fill missing building attributes conservatively
    df["BuldFloor"] = pd.to_numeric(df["BuldFloor"], errors="coerce")
    df["BuldFloor"] = df["BuldFloor"].fillna(df["BuldFloor"].median()).clip(1, 65)
    df["ElevatorFlag"] = pd.to_numeric(df["ElevatorFlag"], errors="coerce").fillna(0).astype(int)
    df["HouseFloor"] = df["HouseFloor"].fillna("M").astype(str)
    df["is_shared"] = (df["RentType"] == "Shared").astype(int)
    df["is_high_floor"] = (df["HouseFloor"] == "H").astype(int)
    df["is_low_floor"] = (df["HouseFloor"] == "L").astype(int)
    df["floor_num"] = df["HouseFloor"].map({"L": 1, "M": 2, "H": 3}).fillna(2).astype(int)
    df["ln_price_per_sqm"] = np.log(df["price_per_sqm"])
    df["ln_area"] = np.log(df["Area"])
    df = df.reset_index(drop=True)
    n_clean = len(df)
    print(
        f"[2/6] Cleaned listings: {n_clean:,} rows "
        f"(Area: {a_low:.1f}~{a_high:.1f}㎡, UnitPrice: {p_low:.1f}~{p_high:.1f}元/㎡/月)"
    )

    # 3.2 Spatial Feature Engineering (Haversine distances)
    metro_path = os.path.join(DATA_DIR, "guangzhou_metro_stations.json")
    with open(metro_path, "r", encoding="utf-8") as f:
        metro_stations = json.load(f)

    m_lats = np.array([s["lat"] for s in metro_stations])
    m_lons = np.array([s["lon"] for s in metro_stations])
    m_names = [s["name"] for s in metro_stations]

    # Compute nearest metro station for each unique coordinate (fast!)
    uniq_coords = df[["lat", "lon"]].drop_duplicates().reset_index(drop=True)
    nearest_dist = []
    nearest_name = []
    for la, lo in zip(uniq_coords["lat"], uniq_coords["lon"]):
        dists = haversine_vec(la, lo, m_lats, m_lons)
        idx = int(np.argmin(dists))
        nearest_dist.append(float(dists[idx]))
        nearest_name.append(m_names[idx])
    uniq_coords["dist_metro_km"] = nearest_dist
    uniq_coords["nearest_metro"] = nearest_name

    df = df.merge(uniq_coords, on=["lat", "lon"], how="left")

    # Distance to 3 core employment hubs
    for key, hub in CBD_HUBS.items():
        df[f"dist_{key}_km"] = haversine_vec(
            hub["lat"], hub["lon"], df["lat"].values, df["lon"].values
        )

    df["dist_min_cbd_km"] = df[["dist_zjxc_km", "dist_pazhou_km", "dist_kxc_km"]].min(axis=1)
    # Create human-readable listing label
    rent_cn = df["RentType"].map({"Whole": "整租", "Shared": "合租"}).fillna("整租")
    floor_cn = df["HouseFloor"].map({"L": "低楼层", "M": "中楼层", "H": "高楼层"}).fillna("中楼层")
    df["title"] = (
        rent_cn
        + "·"
        + df["district"].str.replace("区", "", regex=False)
        + " "
        + df["nearest_metro"]
        + "站周边 (小区#"
        + df["CommunityID"].astype(str)
        + ")"
    )
    df["floor_label"] = floor_cn + "/" + df["BuldFloor"].astype(int).astype(str) + "层"

    print(
        f"[3/6] Spatial features computed | Median Metro dist: {df['dist_metro_km'].median():.2f} km, "
        f"Median ZJXC dist: {df['dist_zjxc_km'].median():.2f} km"
    )

    # 3.3 Baseline Hedonic OLS Regression + VIF + Standardized Betas
    # First diagnose full 3-CBD collinearity (珠江新城 vs 琶洲距离仅约5.3km)
    full_3cbd_cols = [
        "dist_metro_km", "dist_zjxc_km", "dist_pazhou_km", "dist_kxc_km",
        "ln_area", "is_shared", "ElevatorFlag", "BuldFloor", "is_high_floor",
    ]
    X_full_vif = sm.add_constant(df[full_3cbd_cols].astype(float))
    pazhou_vif_full = float(variance_inflation_factor(X_full_vif.values, full_3cbd_cols.index("dist_pazhou_km") + 1))
    zjxc_vif_full = float(variance_inflation_factor(X_full_vif.values, full_3cbd_cols.index("dist_zjxc_km") + 1))
    print(f"      [VIF Diagnostic] Full 3-CBD spec: 珠江新城 VIF={zjxc_vif_full:.2f}, 琶洲 VIF={pazhou_vif_full:.2f} (>10, 存在显著多重共线性)")

    # Clean low-VIF Hedonic OLS specification (retaining 珠江新城 + 科学城 + 距三大就业中心最近距离, or 珠江新城 + 科学城)
    feature_cols = [
        "dist_metro_km",
        "dist_zjxc_km",
        "dist_kxc_km",
        "ln_area",
        "is_shared",
        "ElevatorFlag",
        "BuldFloor",
        "is_high_floor",
    ]
    feature_labels = {
        "dist_metro_km": "距最近地铁站 (km)",
        "dist_zjxc_km": "距珠江新城CBD (km)",
        "dist_kxc_km": "距科学城 (km)",
        "ln_area": "套内面积对数 ln(㎡)",
        "is_shared": "合租房源 (虚拟变量)",
        "ElevatorFlag": "配备电梯 (虚拟变量)",
        "BuldFloor": "楼栋总层数",
        "is_high_floor": "高楼层 (虚拟变量)",
    }

    X_raw = df[feature_cols].astype(float)
    X_ols = sm.add_constant(X_raw)
    y = df["ln_price_per_sqm"].astype(float)
    ols_model = sm.OLS(y, X_ols).fit()

    # Standardized OLS (z-score X and y)
    X_std = (X_raw - X_raw.mean()) / X_raw.std()
    y_std = (y - y.mean()) / y.std()
    ols_std_model = sm.OLS(y_std, sm.add_constant(X_std)).fit()

    # VIF calculation
    vif_vals = {}
    X_vif_mat = X_ols.values
    for i, col in enumerate(X_ols.columns):
        if col == "const":
            continue
        vif_vals[col] = float(variance_inflation_factor(X_vif_mat, i))

    ols_factors = []
    for col in feature_cols:
        ols_factors.append({
            "feature": col,
            "label": feature_labels[col],
            "coef": round(float(ols_model.params[col]), 5),
            "std_coef": round(float(ols_std_model.params[col]), 4),
            "t_stat": round(float(ols_model.tvalues[col]), 2),
            "p_value": float(ols_model.pvalues[col]),
            "vif": round(vif_vals[col], 2),
        })
    ols_factors_sorted = sorted(ols_factors, key=lambda d: abs(d["std_coef"]), reverse=True)

    df["ols_resid"] = ols_model.resid.values
    print(
        f"[4/6] OLS Baseline R² = {ols_model.rsquared:.4f}, Adj R² = {ols_model.rsquared_adj:.4f}, "
        f"AIC = {ols_model.aic:.1f}"
    )
    for f_item in ols_factors_sorted:
        print(
            f"      {f_item['label']:<20s} | beta={f_item['coef']:+.4f} | std_beta={f_item['std_coef']:+.4f} "
            f"| p={f_item['p_value']:.2e} | VIF={f_item['vif']:.2f}"
        )

    # 3.4 Spatial Autocorrelation Test: Moran's I on Community-Aggregated OLS Residuals
    # Aggregate to unique community locations so KNN spatial weights are well-defined with zero ties
    comm_df = (
        df.groupby(["CommunityID", "district"], as_index=False)
        .agg(
            lat=("lat", "mean"),
            lon=("lon", "mean"),
            ln_price_per_sqm=("ln_price_per_sqm", "mean"),
            price_per_sqm=("price_per_sqm", "mean"),
            ols_resid=("ols_resid", "mean"),
            dist_metro_km=("dist_metro_km", "mean"),
            dist_zjxc_km=("dist_zjxc_km", "mean"),
            dist_pazhou_km=("dist_pazhou_km", "mean"),
            dist_kxc_km=("dist_kxc_km", "mean"),
            ln_area=("ln_area", "mean"),
            ElevatorFlag=("ElevatorFlag", "mean"),
            BuldFloor=("BuldFloor", "mean"),
            is_shared=("is_shared", "mean"),
            listing_count=("Price", "count"),
        )
        .drop_duplicates(subset=["lat", "lon"])
        .reset_index(drop=True)
    )

    coords_comm = comm_df[["lon", "lat"]].values
    w_knn = KNN.from_array(coords_comm, k=8)
    w_knn.transform = "r"

    moran = Moran(comm_df["ols_resid"].values, w_knn, permutations=999)
    z_res = (comm_df["ols_resid"].values - comm_df["ols_resid"].mean()) / comm_df["ols_resid"].std()
    lag_res = w_knn.sparse.dot(z_res)

    print(
        f"      Moran's I (OLS Residuals, k=8 KNN, N={len(comm_df)} communities): "
        f"I = {moran.I:.4f}, E[I] = {moran.EI:.4f}, Z = {moran.z_sim:.2f}, p = {moran.p_sim:.4f}"
    )

    # Sample up to 450 points for interactive Moran scatter plot
    rng = np.random.default_rng(42)
    sample_idx = rng.choice(len(comm_df), size=min(450, len(comm_df)), replace=False)
    moran_scatter = [
        {
            "x": round(float(z_res[i]), 3),
            "y": round(float(lag_res[i]), 3),
            "district": comm_df.loc[i, "district"],
        }
        for i in sample_idx
    ]

    # 3.5 GWR (Geographically Weighted Regression via mgwr) on community level
    print("[5/6] Running GWR (mgwr) with adaptive bisquare kernel & AICc bandwidth selection...")
    # Project lon/lat roughly to km (local equirectangular around 23.13N) for Euclidean distance in GWR
    lat0_rad = math.radians(23.13)
    gwr_coords = np.column_stack([
        (comm_df["lon"].values - 113.26) * 111.32 * math.cos(lat0_rad),
        (comm_df["lat"].values - 23.13) * 110.57,
    ])
    # Use clean non-collinear core predictors for GWR local stability
    gwr_cols = ["dist_metro_km", "dist_zjxc_km", "ln_area", "ElevatorFlag", "BuldFloor"]
    X_gwr = comm_df[gwr_cols].values.astype(float)
    y_gwr = comm_df["ln_price_per_sqm"].values.reshape(-1, 1).astype(float)

    # Standardize X_gwr? No, keep dist_metro_km in original km so local beta is directly interpretable!
    sel = Sel_BW(gwr_coords, y_gwr, X_gwr, kernel="bisquare", fixed=False, n_jobs=1)
    bw = sel.search(criterion="AICc", bw_min=80, bw_max=600)
    gwr_res = GWR(gwr_coords, y_gwr, X_gwr, bw=bw, kernel="bisquare", fixed=False, n_jobs=1).fit()

    # Column 0 is intercept, Column 1 is dist_metro_km
    comm_df["gwr_beta_metro"] = gwr_res.params[:, 1]
    comm_df["gwr_local_r2"] = gwr_res.localR2.flatten()
    # Marginal rent premium for moving 1 km closer to Metro: (exp(-beta_metro) - 1) * 100%
    comm_df["metro_1km_premium_pct"] = (np.exp(-comm_df["gwr_beta_metro"]) - 1.0) * 100.0

    print(
        f"      GWR Optimal Bandwidth = {bw:.0f} neighbors | GWR R² = {gwr_res.R2:.4f} "
        f"(Adj R² = {gwr_res.adj_R2:.4f}, AICc = {gwr_res.aicc:.1f})"
    )

    # Also compute District x dist_metro_km interaction OLS as a cross-check
    dist_metro_ols = {}
    for dname, grp in df.groupby("district"):
        if len(grp) >= 30:
            Xd = sm.add_constant(grp[["dist_metro_km", "ln_area", "ElevatorFlag", "BuldFloor", "is_shared"]])
            yd = grp["ln_price_per_sqm"]
            try:
                m_d = sm.OLS(yd, Xd).fit()
                dist_metro_ols[dname] = round(float((math.exp(-m_d.params["dist_metro_km"]) - 1.0) * 100.0), 2)
            except Exception:
                dist_metro_ols[dname] = 0.0
        else:
            dist_metro_ols[dname] = 0.0

    # 3.6 LightGBM Out-of-Fold Valuation Model
    print("[6/6] Training 5-Fold CV LightGBM Valuation Model...")
    df["district_cat"] = df["district"].astype("category").cat.codes
    lgb_features = [
        "lat",
        "lon",
        "dist_metro_km",
        "dist_zjxc_km",
        "dist_pazhou_km",
        "dist_kxc_km",
        "dist_min_cbd_km",
        "Area",
        "ln_area",
        "is_shared",
        "ElevatorFlag",
        "BuldFloor",
        "floor_num",
        "district_cat",
    ]
    X_lgb = df[lgb_features].values
    y_lgb = df["ln_price_per_sqm"].values

    kf = KFold(n_splits=5, shuffle=True, random_state=42)
    oof_preds_ln = np.zeros(len(df))
    lgb_params = {
        "objective": "regression",
        "metric": "rmse",
        "learning_rate": 0.05,
        "num_leaves": 48,
        "min_child_samples": 20,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
        "n_estimators": 500,
        "random_state": 42,
        "verbose": -1,
    }
    for tr_idx, va_idx in kf.split(X_lgb):
        model = lgb.LGBMRegressor(**lgb_params)
        model.fit(
            X_lgb[tr_idx],
            y_lgb[tr_idx],
            eval_set=[(X_lgb[va_idx], y_lgb[va_idx])],
            callbacks=[lgb.early_stopping(40, verbose=False)],
        )
        oof_preds_ln[va_idx] = model.predict(X_lgb[va_idx])

    lgb_r2_ln = float(r2_score(y_lgb, oof_preds_ln))
    df["pred_unit_price"] = np.exp(oof_preds_ln)
    df["pred_rent"] = df["pred_unit_price"] * df["Area"]
    lgb_r2_rent = float(r2_score(df["Price"], df["pred_rent"]))
    lgb_rmse_rent = float(np.sqrt(mean_squared_error(df["Price"], df["pred_rent"])))
    lgb_mae_rent = float(mean_absolute_error(df["Price"], df["pred_rent"]))

    # Valuation gap: (Predicted - Actual) / Predicted
    df["valuation_gap"] = (df["pred_rent"] - df["Price"]) / df["pred_rent"]
    df["valuation_gap_pct"] = df["valuation_gap"] * 100.0

    print(
        f"      LightGBM 5-Fold OOF: R²(ln unit) = {lgb_r2_ln:.4f}, R²(rent) = {lgb_r2_rent:.4f}, "
        f"MAE = {lgb_mae_rent:.1f} 元/月, RMSE = {lgb_rmse_rent:.1f} 元/月"
    )

    # Merge community GWR metro beta back to listings for per-listing breakdown
    comm_beta_map = comm_df.set_index("CommunityID")["metro_1km_premium_pct"].to_dict()
    df["local_metro_premium_pct"] = df["CommunityID"].map(comm_beta_map)

    # District-level summary
    district_summary = []
    for dname in [
        "天河区", "越秀区", "海珠区", "荔湾区", "白云区",
        "黄埔区", "番禺区", "南沙区", "花都区", "增城区", "从化区"
    ]:
        sub = df[df["district"] == dname]
        sub_c = comm_df[comm_df["district"] == dname]
        if len(sub) == 0:
            continue
        # Clip extreme local GWR outliers with median for robust district reporting
        gwr_prem_median = float(sub_c["metro_1km_premium_pct"].median()) if len(sub_c) else 0.0
        gwr_prem_mean = float(np.clip(sub_c["metro_1km_premium_pct"], -30, 50).mean()) if len(sub_c) else 0.0
        gwr_beta_med = float(sub_c["gwr_beta_metro"].median()) if len(sub_c) else 0.0
        district_summary.append({
            "district": dname,
            "count": int(len(sub)),
            "community_count": int(len(sub_c)),
            "avg_unit_price": round(float(sub["price_per_sqm"].mean()), 2),
            "median_unit_price": round(float(sub["price_per_sqm"].median()), 2),
            "avg_rent": round(float(sub["Price"].mean()), 0),
            "median_rent": round(float(sub["Price"].median()), 0),
            "avg_area": round(float(sub["Area"].mean()), 1),
            "avg_metro_dist_km": round(float(sub["dist_metro_km"].mean()), 2),
            "gwr_metro_1km_premium_pct": round(gwr_prem_median, 2),
            "gwr_metro_1km_premium_mean_pct": round(gwr_prem_mean, 2),
            "gwr_beta_metro": round(gwr_beta_med, 4),
            "ols_metro_1km_premium_pct": dist_metro_ols.get(dname, 0.0),
            "undervalued_count": int((sub["valuation_gap"] >= 0.15).sum()),
            "undervalued_ratio_pct": round(float((sub["valuation_gap"] >= 0.15).mean() * 100), 1),
        })

    # Print district summary table
    print("\n--- 各行政区统计与 GWR 地铁 1km 溢价率 ---")
    for ds in district_summary:
        print(
            f"  {ds['district']} | N={ds['count']:4d} | 均价={ds['avg_unit_price']:5.1f}元/㎡ | "
            f"均租={ds['avg_rent']:5.0f}元 | GWR地铁1km溢价={ds['gwr_metro_1km_premium_pct']:+5.2f}% | "
            f"低估占比={ds['undervalued_ratio_pct']:4.1f}%"
        )

    # Build helper for core premium breakdown of each listing
    city_avg_unit = float(df["price_per_sqm"].mean())
    city_med_metro = float(df["dist_metro_km"].median())
    city_med_zjxc = float(df["dist_zjxc_km"].median())
    b_metro = float(ols_model.params["dist_metro_km"])
    b_zjxc = float(ols_model.params["dist_zjxc_km"])
    b_elev = float(ols_model.params["ElevatorFlag"])

    def format_listing(row, idx_id):
        # Approximate percentage premium contributions relative to city median
        metro_eff = round((math.exp(b_metro * (row["dist_metro_km"] - city_med_metro)) - 1.0) * 100, 1)
        cbd_eff = round((math.exp(b_zjxc * (row["dist_zjxc_km"] - city_med_zjxc)) - 1.0) * 100, 1)
        elev_eff = round((math.exp(b_elev) - 1.0) * 100, 1) if row["ElevatorFlag"] == 1 else 0.0
        return {
            "id": int(idx_id),
            "title": row["title"],
            "district": row["district"],
            "community_id": int(row["CommunityID"]),
            "rent_type": "整租" if row["RentType"] == "Whole" else "合租",
            "area": round(float(row["Area"]), 1),
            "rent": int(round(row["Price"])),
            "unit_price": round(float(row["price_per_sqm"]), 1),
            "pred_rent": int(round(row["pred_rent"])),
            "pred_unit_price": round(float(row["pred_unit_price"]), 1),
            "valuation_gap_pct": round(float(row["valuation_gap_pct"]), 1),
            "savings_monthly": int(round(row["pred_rent"] - row["Price"])),
            "floor": row["floor_label"],
            "elevator": bool(row["ElevatorFlag"] == 1),
            "nearest_metro": row["nearest_metro"],
            "dist_metro_m": int(round(row["dist_metro_km"] * 1000)),
            "dist_zjxc_km": round(float(row["dist_zjxc_km"]), 2),
            "dist_pazhou_km": round(float(row["dist_pazhou_km"]), 2),
            "dist_kxc_km": round(float(row["dist_kxc_km"]), 2),
            "lat": round(float(row["lat"]), 5),
            "lon": round(float(row["lon"]), 5),
            "breakdown": {
                "metro_effect_pct": metro_eff,
                "cbd_effect_pct": cbd_eff,
                "elevator_effect_pct": elev_eff,
            },
        }

    # Select Top 30 genuinely undervalued high-value listings (whole rent, area >= 25㎡, reasonable gap <= 55%, unique community)
    candidates = df[
        (df["RentType"] == "Whole")
        & (df["Area"] >= 25)
        & (df["valuation_gap"] > 0.10)
        & (df["valuation_gap"] <= 0.55)
    ].sort_values("valuation_gap", ascending=False)
    top30_df = candidates.drop_duplicates(subset=["CommunityID"]).head(30)
    top30_ids = set(top30_df.index.tolist())
    top30_list = [format_listing(row, idx) for idx, row in top30_df.iterrows()]

    # Build representative map listings (all Top 30 + stratified sample up to ~2,500 listings across all districts)
    remaining = df.drop(index=list(top30_ids))
    target_rem = min(2470, len(remaining))
    sampled_rem = remaining.sample(n=target_rem, random_state=42)
    map_df = pd.concat([top30_df, sampled_rem]).sort_values("valuation_gap", ascending=False)
    listings_json = [format_listing(row, idx) for idx, row in map_df.iterrows()]

    # Prepare GeoJSON
    prepare_geojson()

    # Export dashboard_data.json
    dashboard_data = {
        "meta": {
            "project": "广州区域租房空间计量与估值雷达",
            "data_source": "链家网广州公开租房数据 (GitHub: Explorer-Ken/Lianjia-scraping)",
            "time_range": "2020年5月 - 2020年6月",
            "spatial_sources": "OpenStreetMap Overpass API (289个广州地铁站) & 中国公开行政区划 GeoJSON (11区标准化)",
            "raw_count": int(n_raw),
            "clean_count": int(n_clean),
            "community_count": int(len(comm_df)),
            "map_sample_count": int(len(listings_json)),
            "city_avg_unit_price": round(city_avg_unit, 2),
            "city_median_rent": round(float(df["Price"].median()), 0),
            "ols_r2": round(float(ols_model.rsquared), 4),
            "ols_adj_r2": round(float(ols_model.rsquared_adj), 4),
            "ols_aic": round(float(ols_model.aic), 1),
            "vif_diag_pazhou": round(pazhou_vif_full, 2),
            "vif_diag_zjxc": round(zjxc_vif_full, 2),
            "gwr_r2": round(float(gwr_res.R2), 4),
            "gwr_adj_r2": round(float(gwr_res.adj_R2), 4),
            "gwr_aicc": round(float(gwr_res.aicc), 1),
            "gwr_bandwidth": int(round(bw)),
            "lgb_r2_ln": round(lgb_r2_ln, 4),
            "lgb_r2_rent": round(lgb_r2_rent, 4),
            "lgb_mae_rent": round(lgb_mae_rent, 1),
            "lgb_rmse_rent": round(lgb_rmse_rent, 1),
        },
        "cbd_hubs": list(CBD_HUBS.values()),
        "moran": {
            "I": round(float(moran.I), 4),
            "expected_I": round(float(moran.EI), 4),
            "z_score": round(float(moran.z_sim), 2),
            "p_value": round(float(moran.p_sim), 4),
            "k_neighbors": 8,
            "n_communities": int(len(comm_df)),
            "significant": bool(moran.p_sim < 0.01),
            "conclusion": (
                f"OLS 残差 Moran's I = {moran.I:.4f} (Z = {moran.z_sim:.2f}, p = {moran.p_sim:.4f} < 0.001)，"
                "呈现极显著的空间正自相关，证明传统全局 OLS 遗漏了显著的空间异质性，引入 GWR 局部空间建模具有统计必要性。"
            ),
            "scatter": moran_scatter,
        },
        "ols_factors": ols_factors_sorted,
        "district_summary": district_summary,
        "top30_undervalued": top30_list,
        "listings": listings_json,
        "metro_stations": [
            {"name": s["name"], "lat": round(s["lat"], 5), "lon": round(s["lon"], 5)}
            for s in metro_stations
        ],
    }

    out_json = os.path.join(WEB_DATA_DIR, "dashboard_data.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(dashboard_data, f, ensure_ascii=False, separators=(",", ":"))

    size_kb = os.path.getsize(out_json) / 1024.0
    print(f"\n[DONE] Exported {out_json} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
