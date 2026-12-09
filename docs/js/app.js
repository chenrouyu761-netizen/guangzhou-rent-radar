/**
 * 广州区域租房空间计量与估值雷达 — 纯静态交互式前端核心逻辑
 * Zero backend dependency. Loads web/data/dashboard_data.json & web/data/guangzhou_districts.geojson.
 */

let APP_DATA = null;
let GEO_DATA = null;
let map = null;
let districtLayer = null;
let listingsLayer = null;
let metroLayer = null;
let cbdLayer = null;
let highlightMarker = null;
let canvasRenderer = null;

// UI State
const state = {
  district: "ALL",
  budget: "ALL",
  metroMaxM: "ALL",
  rentType: "ALL",
  mapMode: "price", // 'price' | 'value'
  showMetro: false,
  showCBD: true,
  selectedListingId: null,
};

// Color helpers
function getUnitPriceColor(price) {
  if (price >= 85) return "#e11d48"; // rose-600
  if (price >= 68) return "#f97316"; // orange-500
  if (price >= 52) return "#f59e0b"; // amber-500
  if (price >= 38) return "#38bdf8"; // sky-400
  return "#0284c7"; // sky-600
}

function getDistrictPriceColor(avg) {
  if (avg >= 70) return "#be123c";
  if (avg >= 58) return "#ea580c";
  if (avg >= 45) return "#d97706";
  if (avg >= 30) return "#0284c7";
  return "#1d4ed8";
}

function getValuationColor(gapPct) {
  if (gapPct >= 22) return "#10b981"; // strong undervalued emerald
  if (gapPct >= 10) return "#34d399"; // moderate undervalued
  if (gapPct >= -5) return "#64748b"; // fair
  if (gapPct >= -18) return "#f59e0b"; // slightly overvalued
  return "#f43f5e"; // overvalued
}

function getDistrictUndervaluedColor(ratio) {
  if (ratio >= 18) return "#059669";
  if (ratio >= 16) return "#10b981";
  if (ratio >= 15) return "#0d9488";
  if (ratio >= 14.4) return "#0284c7";
  return "#334155";
}

// -------------------------------------------------------------------------
// Bootstrap
// -------------------------------------------------------------------------
async function init() {
  try {
    const [dataRes, geoRes] = await Promise.all([
      fetch("data/dashboard_data.json"),
      fetch("data/guangzhou_districts.geojson"),
    ]);
    if (!dataRes.ok || !geoRes.ok) {
      throw new Error("无法加载静态数据文件，请通过本地 HTTP 服务访问（如 python -m http.server）");
    }
    APP_DATA = await dataRes.json();
    GEO_DATA = await geoRes.json();

    renderHeaderKPIs();
    populateDistrictSelect();
    initMap();
    bindEvents();
    applyFiltersAndRender();
    renderBottomCharts();
  } catch (err) {
    console.error(err);
    document.getElementById("radarList").innerHTML = `
      <div style="color:#fb7185;padding:16px;font-size:12px;line-height:1.6;">
        <strong>数据加载失败：</strong>${err.message}<br/>
        请使用本地 HTTP 服务器启动预览：<br/>
        <code>cd web && python -m http.server 8000</code>
      </div>`;
  }
}

function renderHeaderKPIs() {
  const m = APP_DATA.meta;
  document.getElementById("kpiClean").textContent = `${m.clean_count.toLocaleString()} 套`;
  document.getElementById("kpiAvgPrice").textContent = `${m.city_avg_unit_price.toFixed(1)} 元/㎡`;
  document.getElementById("kpiR2").textContent = `${(m.ols_r2 * 100).toFixed(1)}% → ${(m.gwr_r2 * 100).toFixed(1)}%`;
  document.getElementById("kpiMoran").textContent = `${APP_DATA.moran.I.toFixed(4)}`;
  document.getElementById("kpiLgb").textContent = `${(m.lgb_r2_ln * 100).toFixed(1)}%`;
  document.getElementById("modelMetaText").textContent =
    `样本量 N=${m.clean_count.toLocaleString()}（${m.community_count.toLocaleString()}个小区） | GWR 最优带宽=${m.gwr_bandwidth} 邻域 | LightGBM 月租 MAE=${m.lgb_mae_rent}元`;
}

function populateDistrictSelect() {
  const sel = document.getElementById("filterDistrict");
  APP_DATA.district_summary.forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d.district;
    opt.textContent = `${d.district}（均价 ${d.avg_unit_price}元/㎡ · ${d.count}套）`;
    sel.appendChild(opt);
  });
}

// -------------------------------------------------------------------------
// Leaflet Map Initialization
// -------------------------------------------------------------------------
function initMap() {
  map = L.map("map", {
    center: [23.13, 113.32],
    zoom: 11,
    minZoom: 9,
    maxZoom: 17,
    preferCanvas: true,
    zoomControl: true,
  });

  // Dark Matter basemap (clean geospatial aesthetic, zero API key needed)
  L.tileLayer("https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png", {
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; CARTO',
    subdomains: "abcd",
    maxZoom: 19,
  }).addTo(map);

  canvasRenderer = L.canvas({ padding: 0.5 });

  renderDistrictLayer();
  renderCBDLayer();
  renderMetroLayer();
  updateLegend();
}

function renderDistrictLayer() {
  if (districtLayer) {
    map.removeLayer(districtLayer);
  }
  const summaryMap = {};
  APP_DATA.district_summary.forEach((d) => {
    summaryMap[d.district] = d;
  });

  districtLayer = L.geoJSON(GEO_DATA, {
    style: (feature) => {
      const name = feature.properties.name;
      const info = summaryMap[name];
      const isSelected = state.district === name;
      let fillColor = "#1e293b";
      if (info) {
        fillColor =
          state.mapMode === "price"
            ? getDistrictPriceColor(info.avg_unit_price)
            : getDistrictUndervaluedColor(info.undervalued_ratio_pct);
      }
      return {
        fillColor,
        weight: isSelected ? 2.5 : 1.2,
        opacity: 0.9,
        color: isSelected ? "#38bdf8" : "rgba(148,163,184,0.45)",
        fillOpacity: state.district === "ALL" ? 0.24 : isSelected ? 0.34 : 0.08,
      };
    },
    onEachFeature: (feature, layer) => {
      const name = feature.properties.name;
      const info = summaryMap[name];
      if (info) {
        layer.bindTooltip(
          `<div style="font-size:12px;line-height:1.5;">
            <strong>${name}</strong>（有效样本 ${info.count} 套）<br/>
            平均单价：<b>${info.avg_unit_price} 元/㎡/月</b>（月租中位数 ¥${info.median_rent}）<br/>
            GWR 地铁 1km 溢价率：<b style="color:${info.gwr_metro_1km_premium_pct >= 0 ? "#10b981" : "#f43f5e"}">${info.gwr_metro_1km_premium_pct >= 0 ? "+" : ""}${info.gwr_metro_1km_premium_pct}%</b><br/>
            低估高性价比房源占比：<b>${info.undervalued_ratio_pct}%</b>
          </div>`,
          { sticky: true }
        );
      }
      layer.on("click", () => {
        const sel = document.getElementById("filterDistrict");
        sel.value = state.district === name ? "ALL" : name;
        state.district = sel.value;
        applyFiltersAndRender();
      });
    },
  }).addTo(map);
}

function renderCBDLayer() {
  if (cbdLayer) map.removeLayer(cbdLayer);
  cbdLayer = L.layerGroup();
  APP_DATA.cbd_hubs.forEach((hub) => {
    const icon = L.divIcon({
      className: "cbd-marker",
      html: `<div style="background:rgba(245,158,11,0.92);color:#090e1a;font-weight:700;font-size:11px;padding:3px 7px;border-radius:99px;border:2px solid #fff;white-space:nowrap;box-shadow:0 2px 10px rgba(0,0,0,0.6);">🏢 ${hub.name}</div>`,
      iconSize: [90, 24],
      iconAnchor: [45, 12],
    });
    L.marker([hub.lat, hub.lon], { icon }).addTo(cbdLayer);
  });
  if (state.showCBD) cbdLayer.addTo(map);
}

function renderMetroLayer() {
  if (metroLayer) map.removeLayer(metroLayer);
  metroLayer = L.layerGroup();
  APP_DATA.metro_stations.forEach((st) => {
    L.circleMarker([st.lat, st.lon], {
      renderer: canvasRenderer,
      radius: 3.2,
      color: "#fbbf24",
      weight: 1,
      fillColor: "#fde68a",
      fillOpacity: 0.85,
    })
      .bindTooltip(`🚇 ${st.name}站`, { direction: "top" })
      .addTo(metroLayer);
  });
  if (state.showMetro) metroLayer.addTo(map);
}

// -------------------------------------------------------------------------
// Filtering & Rendering Listings + Radar List
// -------------------------------------------------------------------------
function getFilteredListings() {
  return APP_DATA.listings.filter((item) => {
    if (state.district !== "ALL" && item.district !== state.district) return false;
    if (state.rentType !== "ALL" && item.rent_type !== state.rentType) return false;
    if (state.metroMaxM !== "ALL" && item.dist_metro_m > Number(state.metroMaxM)) return false;
    if (state.budget !== "ALL") {
      const [minB, maxB] = state.budget.split("-").map(Number);
      if (item.rent < minB || item.rent > maxB) return false;
    }
    return true;
  });
}

function buildListingPopupHTML(item) {
  const isUnder = item.valuation_gap_pct >= 0;
  const gapColor = isUnder ? "#34d399" : "#fb7185";
  const gapLabel = isUnder
    ? `低估 ${item.valuation_gap_pct.toFixed(1)}%（月省约 ¥${item.savings_monthly}）`
    : `溢价 ${Math.abs(item.valuation_gap_pct).toFixed(1)}%`;

  const fmtPct = (v) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
  const clsPct = (v) => (v >= 0 ? "pos" : "neg");

  return `
    <div class="popup-box">
      <div class="popup-header">${item.title}</div>
      <div style="color:#94a3b8;font-size:11px;margin-bottom:6px;">
        ${item.district} · ${item.rent_type} · ${item.area}㎡ · ${item.floor} · ${item.elevator ? "有电梯" : "步梯"}
      </div>
      <div style="font-size:12px;font-weight:700;color:${gapColor};margin-bottom:6px;">
        估值雷达判定：${gapLabel}
      </div>
      <div class="popup-compare">
        <div class="popup-metric">
          <div class="lbl">实际挂牌月租</div>
          <div class="val actual">¥${item.rent.toLocaleString()}</div>
          <div class="lbl">${item.unit_price} 元/㎡</div>
        </div>
        <div class="popup-metric">
          <div class="lbl">LightGBM 合理估值</div>
          <div class="val pred">¥${item.pred_rent.toLocaleString()}</div>
          <div class="lbl">${item.pred_unit_price} 元/㎡</div>
        </div>
      </div>
      <div class="popup-breakdown">
        <div class="popup-breakdown-title">核心空间与配置溢价拆解（相对全市中位）</div>
        <div class="breakdown-row">
          <span>🚇 距 ${item.nearest_metro}站 (${item.dist_metro_m}m)</span>
          <strong class="${clsPct(item.breakdown.metro_effect_pct)}">${fmtPct(item.breakdown.metro_effect_pct)}</strong>
        </div>
        <div class="breakdown-row">
          <span>🏢 距珠江新城 (${item.dist_zjxc_km}km)</span>
          <strong class="${clsPct(item.breakdown.cbd_effect_pct)}">${fmtPct(item.breakdown.cbd_effect_pct)}</strong>
        </div>
        <div class="breakdown-row">
          <span>🛗 电梯设施溢价 (${item.elevator ? "配备" : "无"})</span>
          <strong class="${clsPct(item.breakdown.elevator_effect_pct)}">${fmtPct(item.breakdown.elevator_effect_pct)}</strong>
        </div>
        <div class="breakdown-row" style="margin-top:3px;padding-top:3px;border-top:1px dashed rgba(148,163,184,0.2);">
          <span>琶洲 ${item.dist_pazhou_km}km · 科学城 ${item.dist_kxc_km}km</span>
          <span>小区 #${item.community_id}</span>
        </div>
      </div>
    </div>
  `;
}

function applyFiltersAndRender() {
  const filtered = getFilteredListings();

  // Update stats bar
  document.getElementById("filteredCount").textContent = filtered.length.toLocaleString();
  if (filtered.length > 0) {
    const avgP = filtered.reduce((s, x) => s + x.unit_price, 0) / filtered.length;
    document.getElementById("filteredAvgPrice").textContent = `${avgP.toFixed(1)} 元/㎡/月`;
  } else {
    document.getElementById("filteredAvgPrice").textContent = "--";
  }

  // Update district polygons styling
  renderDistrictLayer();

  // Render listing markers on canvas
  if (listingsLayer) {
    map.removeLayer(listingsLayer);
  }
  listingsLayer = L.layerGroup();

  filtered.forEach((item) => {
    const color =
      state.mapMode === "price"
        ? getUnitPriceColor(item.unit_price)
        : getValuationColor(item.valuation_gap_pct);
    const isGem = state.mapMode === "value" && item.valuation_gap_pct >= 20;

    const marker = L.circleMarker([item.lat, item.lon], {
      renderer: canvasRenderer,
      radius: isGem ? 5.2 : 3.8,
      color: isGem ? "#ffffff" : color,
      weight: isGem ? 1.2 : 0.6,
      fillColor: color,
      fillOpacity: isGem ? 0.92 : 0.72,
    });

    marker.bindPopup(() => buildListingPopupHTML(item), { maxWidth: 310 });
    marker.addTo(listingsLayer);
  });
  listingsLayer.addTo(map);

  // Render Radar Ranking List (top 40 undervalued in current filter, prioritizing Top30 gems when unfiltered)
  const listEl = document.getElementById("radarList");
  const isDefaultFilter =
    state.district === "ALL" &&
    state.budget === "ALL" &&
    state.metroMaxM === "ALL" &&
    state.rentType === "ALL";

  const ranked = isDefaultFilter
    ? APP_DATA.top30_undervalued
    : [...filtered].sort((a, b) => b.valuation_gap_pct - a.valuation_gap_pct).slice(0, 40);

  if (ranked.length === 0) {
    listEl.innerHTML = `<div style="color:#64748b;text-align:center;padding:30px 10px;">当前筛选条件下暂无匹配房源，请放宽条件重试。</div>`;
    return;
  }

  listEl.innerHTML = ranked
    .map((item, idx) => {
      const isUnder = item.valuation_gap_pct >= 0;
      const badgeText = isUnder
        ? `低估 ${item.valuation_gap_pct.toFixed(1)}%`
        : `溢价 ${Math.abs(item.valuation_gap_pct).toFixed(1)}%`;
      return `
        <div class="radar-card ${state.selectedListingId === item.id ? "selected" : ""}" data-id="${item.id}">
          <div class="radar-card-top">
            <div class="radar-title-wrap">
              <span class="radar-rank ${idx < 3 ? "top3" : ""}">${idx + 1}</span>
              <span class="radar-title" title="${item.title}">${item.title}</span>
            </div>
            <span class="gap-badge ${isUnder ? "" : "overvalued"}">${badgeText}</span>
          </div>
          <div class="radar-meta">
            <span>${item.district}</span>
            <span>${item.area}㎡ · ${item.rent_type}</span>
            <span>🚇 ${item.nearest_metro} ${item.dist_metro_m}m</span>
          </div>
          <div class="radar-prices">
            <div class="price-actual">¥${item.rent.toLocaleString()}<small>/月 (${item.unit_price}元/㎡)</small></div>
            <div class="price-pred">合理估值 <strong>¥${item.pred_rent.toLocaleString()}</strong></div>
          </div>
        </div>
      `;
    })
    .join("");

  // Bind click-to-fly on each card
  listEl.querySelectorAll(".radar-card").forEach((card) => {
    card.addEventListener("click", () => {
      const id = Number(card.dataset.id);
      const item = ranked.find((x) => x.id === id);
      if (!item) return;
      state.selectedListingId = id;
      listEl.querySelectorAll(".radar-card").forEach((c) => c.classList.remove("selected"));
      card.classList.add("selected");
      flyToListing(item);
    });
  });

  // Fit bounds when filtering to a single district
  if (state.district !== "ALL" && districtLayer) {
    districtLayer.eachLayer((layer) => {
      if (layer.feature && layer.feature.properties.name === state.district) {
        map.flyToBounds(layer.getBounds(), { padding: [30, 30], duration: 0.7 });
      }
    });
  }
}

let chartInstances = [];

function switchMobileTab(tabName) {
  document.body.setAttribute("data-mobile-tab", tabName);
  document.querySelectorAll("#mobileTabbar .mobile-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  if (tabName === "map" && map) {
    setTimeout(() => map.invalidateSize(), 60);
  }
  if (tabName === "insights") {
    setTimeout(() => chartInstances.forEach((c) => c.resize()), 60);
  }
}

function flyToListing(item) {
  if (window.innerWidth <= 768) {
    switchMobileTab("map");
  }
  if (highlightMarker) {
    map.removeLayer(highlightMarker);
  }
  highlightMarker = L.circleMarker([item.lat, item.lon], {
    radius: 10,
    color: "#38bdf8",
    weight: 3,
    fillColor: "#10b981",
    fillOpacity: 0.9,
  }).addTo(map);

  setTimeout(() => {
    map.flyTo([item.lat, item.lon], 15, { duration: 0.85 });
    highlightMarker.bindPopup(buildListingPopupHTML(item), { maxWidth: 280 }).openPopup();
  }, window.innerWidth <= 768 ? 100 : 0);
}

function updateLegend() {
  const el = document.getElementById("mapLegend");
  if (state.mapMode === "price") {
    el.innerHTML = `
      <div class="legend-title">🔥 均价热力图例 (元/㎡/月)</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#e11d48"></span> ≥ 85 元/㎡（核心高价）</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#f97316"></span> 68 – 85 元/㎡</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#f59e0b"></span> 52 – 68 元/㎡</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#38bdf8"></span> 38 – 52 元/㎡</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#0284c7"></span> &lt; 38 元/㎡（外围洼地）</div>
    `;
  } else {
    el.innerHTML = `
      <div class="legend-title">💎 估值偏差图例 (预测-实际)/预测</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#10b981"></span> ≥ +22%（极高性价比）</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#34d399"></span> +10% ~ +22%（被低估）</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#64748b"></span> -5% ~ +10%（合理区间）</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#f59e0b"></span> -18% ~ -5%（轻度溢价）</div>
      <div class="legend-item"><span class="legend-swatch" style="background:#f43f5e"></span> &lt; -18%（明显高估）</div>
    `;
  }
}

// -------------------------------------------------------------------------
// UI Event Listeners
// -------------------------------------------------------------------------
function bindEvents() {
  document.getElementById("filterDistrict").addEventListener("change", (e) => {
    state.district = e.target.value;
    if (state.district === "ALL") {
      map.flyTo([23.13, 113.32], 11, { duration: 0.7 });
    }
    applyFiltersAndRender();
  });

  document.getElementById("filterBudget").addEventListener("change", (e) => {
    state.budget = e.target.value;
    applyFiltersAndRender();
  });

  document.querySelectorAll("#metroFilterGroup .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#metroFilterGroup .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.metroMaxM = btn.dataset.val;
      applyFiltersAndRender();
    });
  });

  document.querySelectorAll("#rentTypeGroup .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#rentTypeGroup .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.rentType = btn.dataset.val;
      applyFiltersAndRender();
    });
  });

  document.getElementById("btnReset").addEventListener("click", () => {
    state.district = "ALL";
    state.budget = "ALL";
    state.metroMaxM = "ALL";
    state.rentType = "ALL";
    document.getElementById("filterDistrict").value = "ALL";
    document.getElementById("filterBudget").value = "ALL";
    document.querySelectorAll("#metroFilterGroup .filter-pill").forEach((b, i) => b.classList.toggle("active", i === 0));
    document.querySelectorAll("#rentTypeGroup .filter-pill").forEach((b, i) => b.classList.toggle("active", i === 0));
    map.flyTo([23.13, 113.32], 11, { duration: 0.7 });
    applyFiltersAndRender();
  });

  // Map View Mode Switcher
  document.querySelectorAll(".map-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".map-mode-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.mapMode = btn.dataset.mode;
      updateLegend();
      applyFiltersAndRender();
    });
  });

  document.getElementById("btnToggleCBD").addEventListener("click", (e) => {
    state.showCBD = !state.showCBD;
    e.target.classList.toggle("active", state.showCBD);
    if (state.showCBD) cbdLayer.addTo(map);
    else map.removeLayer(cbdLayer);
  });

  document.getElementById("btnToggleMetro").addEventListener("click", (e) => {
    state.showMetro = !state.showMetro;
    e.target.classList.toggle("active", state.showMetro);
    if (state.showMetro) metroLayer.addTo(map);
    else map.removeLayer(metroLayer);
  });

  // Mobile bottom tab switcher
  document.body.setAttribute("data-mobile-tab", "radar");
  document.querySelectorAll("#mobileTabbar .mobile-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchMobileTab(btn.dataset.tab));
  });
}

// -------------------------------------------------------------------------
// Bottom 3 Interactive ECharts Statistical Visualizations
// -------------------------------------------------------------------------
function renderBottomCharts() {
  renderMetroPremiumChart();
  renderOlsFactorsChart();
  renderMoranScatterChart();
}

function renderMetroPremiumChart() {
  const chart = echarts.init(document.getElementById("chartMetroPremium"));
  chartInstances.push(chart);
  const sorted = [...APP_DATA.district_summary].sort(
    (a, b) => b.gwr_metro_1km_premium_pct - a.gwr_metro_1km_premium_pct
  );

  chart.setOption({
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      backgroundColor: "#0f172a",
      borderColor: "#334155",
      textStyle: { color: "#f1f5f9", fontSize: 12 },
      formatter: (params) => {
        const idx = params[0].dataIndex;
        const d = sorted[idx];
        return `
          <strong>${d.district}</strong>（${d.community_count} 个小区）<br/>
          GWR 地铁 1km 溢价率：<b style="color:#34d399">${d.gwr_metro_1km_premium_pct >= 0 ? "+" : ""}${d.gwr_metro_1km_premium_pct}%</b><br/>
          分区 OLS 参考溢价率：<b>${d.ols_metro_1km_premium_pct >= 0 ? "+" : ""}${d.ols_metro_1km_premium_pct}%</b><br/>
          区域平均单价：${d.avg_unit_price} 元/㎡/月
        `;
      },
    },
    grid: { left: 42, right: 16, top: 24, bottom: 38 },
    xAxis: {
      type: "category",
      data: sorted.map((d) => d.district.replace("区", "")),
      axisLabel: { color: "#94a3b8", fontSize: 11, interval: 0 },
      axisLine: { lineStyle: { color: "#334155" } },
    },
    yAxis: {
      type: "value",
      name: "溢价率 (%)",
      nameTextStyle: { color: "#64748b", fontSize: 10 },
      axisLabel: { color: "#94a3b8", fontSize: 10, formatter: "{value}%" },
      splitLine: { lineStyle: { color: "rgba(148,163,184,0.12)" } },
    },
    series: [
      {
        name: "GWR 地铁 1km 溢价率",
        type: "bar",
        barWidth: "56%",
        data: sorted.map((d) => ({
          value: d.gwr_metro_1km_premium_pct,
          itemStyle: {
            color:
              d.gwr_metro_1km_premium_pct >= 6
                ? "#10b981"
                : d.gwr_metro_1km_premium_pct >= 0
                ? "#38bdf8"
                : "#f43f5e",
            borderRadius: d.gwr_metro_1km_premium_pct >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4],
          },
        })),
        label: {
          show: true,
          position: "top",
          color: "#cbd5e1",
          fontSize: 10,
          formatter: (p) => `${p.value >= 0 ? "+" : ""}${p.value.toFixed(1)}%`,
        },
      },
    ],
  });
  window.addEventListener("resize", () => chart.resize());
}

function renderOlsFactorsChart() {
  const chart = echarts.init(document.getElementById("chartOlsFactors"));
  chartInstances.push(chart);
  const factors = [...APP_DATA.ols_factors].reverse();

  chart.setOption({
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      backgroundColor: "#0f172a",
      borderColor: "#334155",
      textStyle: { color: "#f1f5f9", fontSize: 12 },
      formatter: (params) => {
        const f = factors[params[0].dataIndex];
        const pStr = f.p_value < 0.001 ? "< 0.001 ***" : f.p_value.toFixed(4);
        return `
          <strong>${f.label}</strong><br/>
          标准化系数 (Beta)：<b>${f.std_coef >= 0 ? "+" : ""}${f.std_coef}</b><br/>
          原始回归系数：${f.coef >= 0 ? "+" : ""}${f.coef}<br/>
          t 统计量：${f.t_stat} | p 值：${pStr}<br/>
          多重共线性 VIF：<b>${f.vif}</b>
        `;
      },
    },
    grid: { left: 122, right: 32, top: 14, bottom: 26 },
    xAxis: {
      type: "value",
      axisLabel: { color: "#94a3b8", fontSize: 10 },
      splitLine: { lineStyle: { color: "rgba(148,163,184,0.12)" } },
    },
    yAxis: {
      type: "category",
      data: factors.map((f) => f.label),
      axisLabel: { color: "#cbd5e1", fontSize: 11 },
      axisLine: { lineStyle: { color: "#334155" } },
    },
    series: [
      {
        type: "bar",
        barWidth: "56%",
        data: factors.map((f) => ({
          value: f.std_coef,
          itemStyle: {
            color: f.std_coef >= 0 ? "#38bdf8" : "#f59e0b",
            borderRadius: f.std_coef >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4],
          },
        })),
        label: {
          show: true,
          position: "right",
          color: "#cbd5e1",
          fontSize: 10,
          formatter: (p) => `${p.value >= 0 ? "+" : ""}${p.value.toFixed(2)}`,
        },
      },
    ],
  });
  window.addEventListener("resize", () => chart.resize());
}

function renderMoranScatterChart() {
  const m = APP_DATA.moran;
  document.getElementById("moranBadge").textContent = `I = ${m.I.toFixed(4)} | p = ${m.p_value}`;
  document.getElementById("moranStatsInline").innerHTML = `
    <span>Moran's I = ${m.I.toFixed(4)}</span>
    <span>Z = ${m.z_score}</span>
    <span>p = ${m.p_value}</span>
  `;
  document.getElementById("moranConclusionText").textContent = m.conclusion;

  const chart = echarts.init(document.getElementById("chartMoran"));
  chartInstances.push(chart);
  const pts = m.scatter.map((p) => [p.x, p.y, p.district]);
  const linePts = [
    [-3.0, -3.0 * m.I],
    [3.0, 3.0 * m.I],
  ];

  chart.setOption({
    backgroundColor: "transparent",
    tooltip: {
      trigger: "item",
      backgroundColor: "#0f172a",
      borderColor: "#334155",
      textStyle: { color: "#f1f5f9", fontSize: 11 },
      formatter: (p) => {
        if (p.seriesType === "line") return `Moran's I 斜率线 (I = ${m.I})`;
        const [x, y, dist] = p.data;
        const quad = x >= 0 && y >= 0 ? "HH (高-高集聚)" : x < 0 && y < 0 ? "LL (低-低集聚)" : x >= 0 ? "HL (高-低异质)" : "LH (低-高异质)";
        return `<strong>${dist}</strong> · ${quad}<br/>标准化残差：${x}<br/>空间滞后残差：${y}`;
      },
    },
    grid: { left: 38, right: 16, top: 14, bottom: 26 },
    xAxis: {
      type: "value",
      min: -3.2,
      max: 3.2,
      axisLabel: { color: "#94a3b8", fontSize: 10 },
      splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
    },
    yAxis: {
      type: "value",
      min: -2.2,
      max: 2.2,
      axisLabel: { color: "#94a3b8", fontSize: 10 },
      splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
    },
    series: [
      {
        name: "小区残差",
        type: "scatter",
        symbolSize: 5,
        data: pts,
        itemStyle: {
          color: (p) => {
            const [x, y] = p.data;
            if (x >= 0 && y >= 0) return "rgba(244, 63, 94, 0.75)"; // HH
            if (x < 0 && y < 0) return "rgba(56, 189, 248, 0.75)"; // LL
            return "rgba(148, 163, 184, 0.5)";
          },
        },
      },
      {
        name: "Moran's I 拟合线",
        type: "line",
        data: linePts,
        showSymbol: false,
        lineStyle: { color: "#10b981", width: 2, type: "solid" },
      },
    ],
  });
  window.addEventListener("resize", () => chart.resize());
}

document.addEventListener("DOMContentLoaded", init);
