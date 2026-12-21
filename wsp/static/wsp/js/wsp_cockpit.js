/* WSP Operational Command & Compliance Cockpit JS */
(function () {
    "use strict";

    let STATE = null;
    const CHARTS = {};
    const DEV_RESPONSES = {};

    function getCookie(name) {
        const m = document.cookie.match("(^|;)\\s*" + name + "\\s*=\\s*([^;]+)");
        return m ? m.pop() : "";
    }

    function csrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return (meta && meta.content) || getCookie("csrftoken") || "";
    }

    function showToast(msg, isError) {
        const el = document.getElementById("wspToast");
        if (!el) return;
        el.textContent = msg;
        el.className = "alert py-2 px-3 mb-2 " + (isError ? "alert-danger" : "alert-success");
        setTimeout(() => el.classList.add("d-none"), 4500);
    }

    async function postJson(url, payload) {
        const resp = await fetch(url, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfToken(),
            },
            body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
            throw new Error(data.error || "Request failed");
        }
        return data;
    }

    async function refreshState() {
        const resp = await fetch("/wsp/api/command-summary/");
        const json = await resp.json();
        if (json && json.ok) {
            STATE.ops_state = json.data;
            renderAll();
            showToast("Live WSP telemetry synced.");
        }
    }

    function esc(str) {
        return String(str == null ? "" : str)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function getThemeTokens() {
        const style = getComputedStyle(document.documentElement);
        const token = (name, fallback) => style.getPropertyValue(name).trim() || fallback;
        return {
            text: token("--theme-text", "#0f172a"),
            muted: token("--theme-muted", "#64748b"),
            surface: token("--theme-surface-strong", token("--theme-surface", "#ffffff")),
            grid: token("--theme-border", "rgba(100, 116, 139, .2)"),
            accent: token("--theme-accent", "#0284c7"),
            success: token("--color-success", "#10b981"),
            warning: token("--color-warning", "#f59e0b"),
            danger: token("--color-danger", "#ef4444"),
            info: token("--color-info", "#0ea5e9"),
        };
    }

    function makeChart(id, cfg) {
        const canvas = document.getElementById(id);
        if (!canvas || typeof Chart === "undefined") return;
        if (CHARTS[id]) {
            CHARTS[id].destroy();
        }

        const theme = getThemeTokens();
        const options = cfg.options || {};
        const suppliedPlugins = options.plugins || {};
        const suppliedLegend = suppliedPlugins.legend || {};
        const suppliedLegendLabels = suppliedLegend.labels || {};
        const suppliedTooltip = suppliedPlugins.tooltip || {};
        const axisDefaults = {
            grid: { color: theme.grid },
            border: { color: theme.grid },
            ticks: { color: theme.muted, maxRotation: 0, autoSkip: true },
        };
        const suppliedScales = options.scales || {};
        const scales = cfg.type === "radar"
            ? {
                r: {
                    grid: { color: theme.grid },
                    angleLines: { color: theme.grid },
                    pointLabels: { color: theme.muted, font: { size: 9 } },
                    ticks: { color: theme.muted, backdropColor: "transparent", maxTicksLimit: 4 },
                    ...(suppliedScales.r || {}),
                },
            }
            : {
                x: { ...axisDefaults, ...(suppliedScales.x || {}) },
                y: { ...axisDefaults, ...(suppliedScales.y || {}) },
                ...Object.fromEntries(Object.entries(suppliedScales).filter(([key]) => !["x", "y"].includes(key))),
            };

        cfg.options = {
            ...options,
            responsive: true,
            maintainAspectRatio: false,
            color: theme.text,
            animation: { duration: 260, ...(options.animation || {}) },
            plugins: {
                ...suppliedPlugins,
                legend: {
                    ...suppliedLegend,
                    labels: {
                        color: theme.muted,
                        usePointStyle: true,
                        boxWidth: 8,
                        boxHeight: 8,
                        padding: 9,
                        ...suppliedLegendLabels,
                    },
                },
                tooltip: {
                    backgroundColor: theme.surface,
                    titleColor: theme.text,
                    bodyColor: theme.text,
                    borderColor: theme.grid,
                    borderWidth: 1,
                    ...suppliedTooltip,
                },
            },
            scales,
        };
        CHARTS[id] = new Chart(canvas.getContext("2d"), cfg);
    }

    function refreshChartThemes() {
        const theme = getThemeTokens();
        Object.values(CHARTS).forEach((chart) => {
            if (!chart || !chart.options) return;
            chart.options.color = theme.text;
            const legendLabels = chart.options.plugins && chart.options.plugins.legend && chart.options.plugins.legend.labels;
            if (legendLabels) legendLabels.color = theme.muted;
            const tooltip = chart.options.plugins && chart.options.plugins.tooltip;
            if (tooltip) {
                tooltip.backgroundColor = theme.surface;
                tooltip.titleColor = theme.text;
                tooltip.bodyColor = theme.text;
                tooltip.borderColor = theme.grid;
            }
            Object.values(chart.options.scales || {}).forEach((scale) => {
                if (scale.grid) scale.grid.color = theme.grid;
                if (scale.border) scale.border.color = theme.grid;
                if (scale.ticks) scale.ticks.color = theme.muted;
                if (scale.pointLabels) scale.pointLabels.color = theme.muted;
                if (scale.angleLines) scale.angleLines.color = theme.grid;
            });
            chart.update("none");
        });
    }

    function renderKpiDetails(key, trigger) {
        if (!STATE || !key) return;
        const dialog = document.getElementById("wspKpiDetails");
        const title = document.getElementById("wspKpiDetailTitle");
        const summary = document.getElementById("wspKpiDetailSummary");
        const items = document.getElementById("wspKpiDetailItems");
        if (!dialog || !title || !summary || !items) return;

        const ops = STATE.ops_state || {};
        const kpis = ops.kpis || {};
        const valueNode = trigger.querySelector("[data-wsp-kpi-value]");
        const cardLabel = trigger.querySelector(".wsp-kpi-lbl");
        const metricTitle = cardLabel ? cardLabel.textContent.trim() : "WSP metric";
        const total = Number(kpis.total_incidents || 0);
        const resolved = Math.round(total * Number(kpis.resolved_pct || 0) / 100);
        const sourceCounts = ops.incident_source_counts || {};
        const detailRows = {
            dev_score: [
                ["WSP development score", `${Number(kpis.dev_score || 0).toFixed(1)}%`],
                ["Implementation score", `${Number(kpis.imp_score || 0).toFixed(1)}%`],
                ["Saved assessments", (ops.assessments || []).length],
                ["Assessment basis", "Weighted WSP development and implementation records"],
            ],
            compliance_pct: [
                ["Overall compliance", `${Number(kpis.compliance_pct || 0).toFixed(1)}%`],
                ["Monitoring records", (ops.compliance_records || []).length],
                ["Recorded location", (ops.compliance_records || [])[0]?.location || "No monitoring record"],
                ["Reporting period", (ops.compliance_records || [])[0] ? `${(ops.compliance_records || [])[0].quarter} ${(ops.compliance_records || [])[0].year}` : "Not recorded"],
            ],
            total_incidents: [
                ["Total incidents", total],
                ["Estimated resolved", resolved],
                ["Estimated open", Math.max(total - resolved, 0)],
                ["WSP tracker", sourceCounts.wsp_native || 0],
                ["Water quality", sourceCounts.qc_water_quality || 0],
                ["Maintenance / quantity", sourceCounts.maintenance_quantity || 0],
            ],
            resolved_pct: [
                ["Resolution rate", `${Number(kpis.resolved_pct || 0).toFixed(1)}%`],
                ["Total incidents", total],
                ["Estimated resolved", resolved],
                ["Estimated still open", Math.max(total - resolved, 0)],
                ["Tracking window", "Latest 120 days across connected project sources"],
            ],
            work_orders_active: [
                ["Active work orders", kpis.work_orders_active || 0],
                ["Recent work orders shown", (ops.work_orders || []).length],
                ...((ops.work_orders || []).filter((order) => String(order.stage || "").toLowerCase() !== "closed").slice(0, 4).map((order) => [order.work_order_no || order.chemical_label || "Work order", `${order.plant || "Treatment plant"} · ${order.stage_label || order.stage || "Active"}`])),
            ],
            ccp_breaches: [
                ["Current CCP breaches", kpis.ccp_breaches || 0],
                ...((ops.ccp_readings || []).filter((reading) => String(reading.status || "").toLowerCase() !== "normal").slice(0, 5).map((reading) => [reading.parameter || "Control point", `${reading.value} ${reading.unit || ""} · ${reading.status || "Review"} · ${reading.plant || "Plant not set"}`])),
            ],
        };

        title.textContent = metricTitle;
        summary.textContent = `Current value: ${valueNode ? valueNode.textContent.trim() : "—"}`;
        items.innerHTML = (detailRows[key] || [["Current status", "Live WSP telemetry"]])
            .map(([label, value]) => `<div class="wsp-kpi-detail"><span class="wsp-kpi-detail__label">${esc(label)}</span><strong class="wsp-kpi-detail__value">${esc(value)}</strong></div>`)
            .join("");
        document.querySelectorAll("[data-wsp-kpi-card]").forEach((card) => card.setAttribute("aria-expanded", String(card === trigger)));
        if (typeof dialog.showModal === "function") dialog.showModal();
        else dialog.setAttribute("open", "");
    }

    function updateKpiValues(kpis) {
        const formatters = {
            dev_score: (value) => `${Number(value || 0).toFixed(1)}%`,
            compliance_pct: (value) => `${Number(value || 0).toFixed(1)}%`,
            total_incidents: (value) => new Intl.NumberFormat().format(Number(value || 0)),
            resolved_pct: (value) => `${Number(value || 0).toFixed(0)}%`,
            work_orders_active: (value) => new Intl.NumberFormat().format(Number(value || 0)),
            ccp_breaches: (value) => new Intl.NumberFormat().format(Number(value || 0)),
        };
        document.querySelectorAll("[data-wsp-kpi-value]").forEach((node) => {
            const key = node.dataset.wspKpiValue;
            if (Object.prototype.hasOwnProperty.call(kpis, key)) node.textContent = formatters[key] ? formatters[key](kpis[key]) : String(kpis[key]);
        });
    }

    // ------------------------------------------------------------------
    // Sidebar Navigation & Header Cascades
    // ------------------------------------------------------------------
    function switchPanel(panelId) {
        document.querySelectorAll(".wsp-panel").forEach((p) => {
            p.classList.toggle("is-active", p.id === panelId);
        });
        document.querySelectorAll(".wsp-nav-btn[data-wsp-nav]").forEach((b) => {
            b.classList.toggle("is-active", b.dataset.wspNav === panelId);
        });
        requestAnimationFrame(() => Object.values(CHARTS).forEach((chart) => chart && chart.resize()));
    }

    function populateDepartmentUnits() {
        const deptEl = document.getElementById("hdrDepartment");
        const unitEl = document.getElementById("hdrOperationalUnit");
        if (!deptEl || !unitEl || !STATE) return;
        const units = (STATE.ops_state.catalogs.department_units || {})[deptEl.value] || [];
        unitEl.innerHTML = units.map((u) => `<option value="${esc(u)}">${esc(u)}</option>`).join("");
    }

    function populateComplianceLocations() {
        const grpEl = document.getElementById("compGroup");
        const locEl = document.getElementById("compLocation");
        if (!grpEl || !locEl || !STATE) return;
        const locs = (STATE.ops_state.catalogs.compliance_locations || {})[grpEl.value] || [];
        locEl.innerHTML = locs.map((l) => `<option value="${esc(l)}">${esc(l)}</option>`).join("");
    }

    function initializeAssessmentBarToggle() {
        const toggle = document.getElementById("wsp-filter-toggle");
        const bar = document.getElementById("wsp-assessment-bar");
        if (!toggle || !bar) return;

        const setExpanded = (expanded) => {
            bar.hidden = !expanded;
            toggle.setAttribute("aria-expanded", String(expanded));
            toggle.setAttribute("aria-label", expanded ? "Hide WSP top bar" : "Show WSP top bar");
            toggle.title = expanded ? "Hide WSP top bar" : "Show WSP top bar";
            const icon = toggle.querySelector("i");
            if (icon) icon.className = expanded ? "fas fa-minus" : "fas fa-plus";
        };

        try {
            setExpanded(window.sessionStorage.getItem("wsp-assessment-bar-expanded") !== "false");
        } catch (error) {
            setExpanded(true);
        }
        toggle.addEventListener("click", () => {
            const expanded = toggle.getAttribute("aria-expanded") !== "true";
            setExpanded(expanded);
            try { window.sessionStorage.setItem("wsp-assessment-bar-expanded", String(expanded)); } catch (error) { /* Browser storage is optional. */ }
        });
    }

    // ------------------------------------------------------------------
    // Render Functions
    // ------------------------------------------------------------------
    function renderOverview() {
        const ops = STATE.ops_state;
        const k = ops.kpis;
        const theme = getThemeTokens();
        updateKpiValues(k);
        const resBadge = document.getElementById("ovResolvedBadge");
        if (resBadge) resBadge.textContent = `${k.resolved_pct}% Resolved`;

        // Incidents & Facility breakdown bar/doughnut
        const fac = ops.incident_facility_breakdown || [];
        makeChart("chartIncidentMix", {
            type: "bar",
            data: {
                labels: fac.map((f) => f.label),
                datasets: [{
                    label: "Incidents (%)",
                    data: fac.map((f) => f.pct),
                    backgroundColor: [theme.danger, theme.warning, "#eab308", theme.info, theme.success],
                }],
            },
            options: { responsive: true, maintainAspectRatio: false },
        });

        // Rainy vs Dry Chemical consumption
        const sc = ops.season_consumption || {};
        const scLabels = Object.keys(sc);
        makeChart("chartSeasonChem", {
            type: "bar",
            data: {
                labels: scLabels,
                datasets: [
                    { label: "Rainy Season (kg/day)", data: scLabels.map((c) => sc[c].rainy), backgroundColor: theme.accent },
                    { label: "Dry Season (kg/day)", data: scLabels.map((c) => sc[c].dry), backgroundColor: theme.warning },
                ],
            },
            options: { responsive: true, maintainAspectRatio: false },
        });

        // Catchment WQI chart (latest 5 catchments)
        const latestByCatch = {};
        (ops.catchment_wqi || []).forEach((r) => {
            if (!latestByCatch[r.catchment]) latestByCatch[r.catchment] = r;
        });
        const wqiItems = Object.values(latestByCatch);
        makeChart("chartCatchmentWqi", {
            type: "bar",
            data: {
                labels: wqiItems.map((x) => x.catchment),
                datasets: [{
                    label: "Weighted Arithmetic WQI",
                    data: wqiItems.map((x) => x.wqi_score),
                    backgroundColor: wqiItems.map((x) =>
                        x.wqi_score <= 25 ? theme.success : x.wqi_score <= 50 ? theme.info : x.wqi_score <= 75 ? theme.warning : theme.danger
                    ),
                }],
            },
            options: { responsive: true, maintainAspectRatio: false },
        });

        // CCP table
        const ccpTbody = document.querySelector("#ovCcpTable tbody");
        if (ccpTbody) {
            ccpTbody.innerHTML = (ops.ccp_readings || []).slice(0, 8).map((c) => `
                <tr>
                    <td><strong>${esc(c.parameter)}</strong><br><small class="text-muted">${esc(c.plant)} · ${esc(c.source)}</small></td>
                    <td><strong>${c.value} ${esc(c.unit)}</strong></td>
                    <td>${c.op_min} - ${c.op_max}</td>
                    <td>${c.cr_min} - ${c.cr_max}</td>
                    <td><span class="wsp-pill wsp-pill--${c.status === "normal" ? "green" : c.status}">${esc(c.status.toUpperCase())}</span></td>
                </tr>
            `).join("");
        }
    }

    function renderDevelopmentMatrix() {
        const container = document.getElementById("devMatrixContainer");
        if (!container) return;
        const sections = STATE.ops_state.catalogs.dev_sections || [];
        const savedScores = STATE.ops_state.dev_sections_scores || [];

        const html = sections.map((sec) => {
            if (!DEV_RESPONSES[sec.code]) DEV_RESPONSES[sec.code] = {};
            const qsHtml = sec.questions.map((q, idx) => {
                const cur = DEV_RESPONSES[sec.code][String(idx)] || "great";
                DEV_RESPONSES[sec.code][String(idx)] = cur;
                return `
                    <tr>
                        <td style="width:55%;">${esc(q)}</td>
                        <td>
                            <div class="wsp-tick-group" data-sec="${esc(sec.code)}" data-qidx="${idx}">
                                ${[["great","Great (100%)"],["somewhat","Somewhat (50%)"],["small","Small (25%)"],["none","None (0%)"]].map(([val, lbl]) => `
                                    <button type="button" class="wsp-tick-btn ${cur === val ? "is-selected" : ""}" data-choice="${val}">${lbl}</button>
                                `).join("")}
                            </div>
                        </td>
                    </tr>
                `;
            }).join("");

            return `
                <div class="mb-3 border rounded p-2">
                    <div class="d-flex justify-content-between align-items-center mb-1">
                        <strong>${esc(sec.title)}</strong>
                        <span class="wsp-pill wsp-pill--blue">Max Weight: ${sec.weight_pct}%</span>
                    </div>
                    <table class="wsp-table"><tbody>${qsHtml}</tbody></table>
                </div>
            `;
        }).join("");

        container.innerHTML = html;

        // Bind tick buttons
        container.querySelectorAll(".wsp-tick-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                const grp = btn.closest(".wsp-tick-group");
                const sec = grp.dataset.sec;
                const qidx = grp.dataset.qidx;
                DEV_RESPONSES[sec][qidx] = btn.dataset.choice;
                grp.querySelectorAll(".wsp-tick-btn").forEach((b) => b.classList.remove("is-selected"));
                btn.classList.add("is-selected");
                recomputeDevPreview();
            });
        });

        makeChart("chartDevSections", {
            type: "horizontalBar" in Chart.controllers ? "horizontalBar" : "bar",
            data: {
                labels: savedScores.map((s) => (s.title || "").slice(0, 20)),
                datasets: [
                    { label: "Max %", data: savedScores.map((s) => s.weight_pct), backgroundColor: "rgba(148,163,184,0.35)" },
                    { label: "Scored %", data: savedScores.map((s) => s.score), backgroundColor: "#0284c7" },
                ],
            },
            options: { indexAxis: "y", responsive: true, maintainAspectRatio: false },
        });
    }

    function recomputeDevPreview() {
        const ratios = { great: 1.0, somewhat: 0.5, small: 0.25, none: 0.0 };
        let total = 0;
        (STATE.ops_state.catalogs.dev_sections || []).forEach((sec) => {
            const perQ = sec.weight_pct / sec.questions.length;
            sec.questions.forEach((_, i) => {
                const c = (DEV_RESPONSES[sec.code] || {})[String(i)] || "none";
                total += perQ * (ratios[c] || 0);
            });
        });
        const badge = document.getElementById("devLiveTotalBadge");
        if (badge) badge.textContent = `Total: ${total.toFixed(1)}% / 100%`;
    }

    function renderImplementationSpider() {
        const stake = Number(document.getElementById("impStakePct")?.value || 0);
        const jar = Number(document.getElementById("impJarPct")?.value || 0);
        const ph = Number(document.getElementById("impPhPct")?.value || 0);
        const cl = Number(document.getElementById("impClPct")?.value || 0);
        const prod = Number(document.getElementById("impProdPct")?.value || 0);
        const eq = Number(document.getElementById("impEquipPct")?.value || 0);
        const sh = Number(document.getElementById("impShortPct")?.value || 0);
        const sop = Number(document.getElementById("impSopPct")?.value || 0);

        const optAvg = Number(((jar + ph + cl) / 3).toFixed(1));
        const badgesEl = document.getElementById("impBandBadges");
        if (badgesEl) {
            const stBand = stake >= 75 ? ["green", "Stakeholder: Green"] : stake >= 40 ? ["orange", "Stakeholder: Orange"] : ["red", "Stakeholder: Red"];
            const optBand = optAvg > 80 ? ["blue", `Optimization: Blue (${optAvg}%)`] : optAvg >= 50 ? ["amber", `Optimization: Yellow (${optAvg}%)`] : ["red", `Optimization: Red (${optAvg}%)`];
            badgesEl.innerHTML = `<span class="wsp-pill wsp-pill--${stBand[0]}">${stBand[1]}</span><span class="wsp-pill wsp-pill--${optBand[0]}">${optBand[1]}</span>`;
        }

        makeChart("chartImpSpider", {
            type: "radar",
            data: {
                labels: ["Stakeholder Engagement", "Process Optimization", "Production Output", "Equipment Readiness", "Short-Term Upgrades", "SOPs & ERPs"],
                datasets: [{
                    label: "KRA Attainment (%)",
                    data: [stake, optAvg, prod, eq, sh, sop],
                    backgroundColor: "rgba(2, 132, 199, 0.22)",
                    borderColor: "#0284c7",
                    pointBackgroundColor: "#10b981",
                }],
            },
            options: { responsive: true, maintainAspectRatio: false },
        });
    }

    function renderVerification() {
        const ops = STATE.ops_state;
        // Geo-Risk SVG Map for Sanitary Survey
        const svg = document.getElementById("sanitaryGeoSvg");
        if (svg) {
            const pts = ops.sanitary_surveys || [];
            if (pts.length) {
                const lats = pts.map((p) => p.lat);
                const lons = pts.map((p) => p.lon);
                const minLat = Math.min(...lats) - 0.04, maxLat = Math.max(...lats) + 0.04;
                const minLon = Math.min(...lons) - 0.04, maxLon = Math.max(...lons) + 0.04;
                const fillMap = { green: "#16a34a", yellow: "#eab308", red: "#dc2626" };
                const nodes = pts.map((p) => {
                    const x = 40 + ((p.lon - minLon) / Math.max(0.01, maxLon - minLon)) * 560;
                    const y = 270 - ((p.lat - minLat) / Math.max(0.01, maxLat - minLat)) * 240;
                    const col = fillMap[p.band] || "#0ea5e9";
                    return `
                        <g>
                            <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="10" fill="${col}" fill-opacity="0.85" stroke="#fff" stroke-width="2">
                                <title>${esc(p.facility)} (${p.year}): Score ${p.score}/20</title>
                            </circle>
                            <text x="${(x + 13).toFixed(1)}" y="${(y + 4).toFixed(1)}" font-size="10" fill="currentColor">${esc(p.facility.split(" ")[0])} (${p.score})</text>
                        </g>
                    `;
                }).join("");
                svg.innerHTML = `<rect x="4" y="4" width="632" height="292" rx="10" fill="none" stroke="rgba(148,163,184,0.3)" stroke-dasharray="4 4"/>${nodes}`;
            }
        }

        // Compliance Table
        const compBody = document.querySelector("#complianceTable tbody");
        if (compBody) {
            compBody.innerHTML = (ops.compliance_records || []).map((c) => `
                <tr>
                    <td>${esc(c.group)}</td>
                    <td><strong>${esc(c.location)}</strong> (${c.year})</td>
                    <td>${esc(c.quarter)}</td>
                    <td>${c.ecoli} / ${c.total_coliforms}</td>
                    <td>${c.ph} / ${c.do}</td>
                    <td>${c.iron} / ${c.manganese} / ${c.aluminium}</td>
                    <td><span class="wsp-pill wsp-pill--${c.compliance_pct >= 90 ? "green" : "amber"}">${c.compliance_pct}%</span></td>
                </tr>
            `).join("");
        }

        // Customer Survey Chart
        const cs = ops.customer_survey_summary || [];
        makeChart("chartCustomerSurvey", {
            type: "bar",
            data: {
                labels: cs.length ? cs.map((r) => String(r.survey_year)) : ["2024", "2025", "2026"],
                datasets: [{
                    label: "Avg Satisfaction (/5)",
                    data: cs.length ? cs.map((r) => Number((r.avg_overall || 0).toFixed(2))) : [4.1, 4.3, 4.4],
                    backgroundColor: "#0ea5e9",
                }],
            },
            options: { responsive: true, maintainAspectRatio: false },
        });

        // Complaints Table
        const cmpBody = document.querySelector("#complaintsTable tbody");
        if (cmpBody) {
            cmpBody.innerHTML = (ops.complaints || []).map((c) => `
                <tr>
                    <td>${esc(c.period)}</td>
                    <td>${esc(c.region)}</td>
                    <td><strong>${esc(c.nature)}</strong></td>
                    <td>${esc(c.findings)}</td>
                    <td><span class="wsp-pill wsp-pill--blue">${esc(c.status)}</span></td>
                    <td>${esc(c.resampling)}</td>
                    <td>${esc(c.recommendation)}</td>
                </tr>
            `).join("");
        }
    }

    function renderIncidents() {
        const ops = STATE.ops_state;
        const k = ops.kpis;
        const pills = document.getElementById("incAnalyticsPills");
        if (pills) {
            pills.innerHTML = `
                <span class="wsp-pill wsp-pill--green">${k.resolved_pct}% Resolved</span>
                <span class="wsp-pill wsp-pill--blue">${k.quality_pct}% Water Quality</span>
                <span class="wsp-pill wsp-pill--amber">${k.quantity_pct}% Water Quantity</span>
            `;
        }
        const tbody = document.querySelector("#incidentsTable tbody");
        if (!tbody) return;
        tbody.innerHTML = (ops.incidents || []).map((i) => `
            <tr>
                <td>
                    <strong>${esc(i.code)}</strong><br>
                    <a href="${esc(i.source_url || "#")}" class="wsp-pill wsp-pill--blue text-decoration-none mt-1" title="Open in source app">${esc(i.source_app || "WSP")} <i class="fas fa-arrow-up-right-from-square ms-1" style="font-size:0.62rem;"></i></a>
                </td>
                <td>${esc(i.date)}</td>
                <td>${esc(i.category_label)}</td>
                <td>${esc(i.facility_label)}<br><strong>${esc(i.location)}</strong></td>
                <td><span class="wsp-pill wsp-pill--${i.alert_zone}">${esc(i.alert_zone.toUpperCase())}</span><br><small>Regulator: ${i.regulator_report ? "YES" : "No"}</small></td>
                <td>${esc(i.description)}<br><small class="text-muted">${esc(i.impact)}</small></td>
                <td>${esc(i.steps_taken)}</td>
                <td>
                    <span class="wsp-pill wsp-pill--blue mb-1">${esc(i.status_label)}</span><br>
                    ${i.is_wsp_native ? `
                        <button class="wsp-btn wsp-btn--danger py-1 px-2" style="font-size:0.7rem;" data-inc-alert="${i.id}" data-escalate="true">Escalate TD/MD</button>
                        <button class="wsp-btn wsp-btn--ghost py-1 px-2 mt-1" style="font-size:0.7rem;" data-inc-resolve="${i.id}">Resolve</button>
                    ` : `
                        <button class="wsp-btn wsp-btn--danger py-1 px-2" style="font-size:0.7rem;" data-ext-escalate="${esc(i.code)}" data-ext-loc="${esc(i.location)}" data-ext-cat="${esc(i.category)}" data-ext-desc="${esc(i.description)}">Dispatch WSP Alert</button>
                        <a href="${esc(i.source_url || "#")}" class="wsp-btn wsp-btn--ghost py-1 px-2 mt-1" style="font-size:0.7rem;">Open Source</a>
                    `}
                </td>
            </tr>
        `).join("");

        tbody.querySelectorAll("[data-inc-alert]").forEach((btn) => {
            btn.addEventListener("click", async () => {
                await postJson(`/wsp/api/incidents/${btn.dataset.incAlert}/alert/`, { escalate: true });
                await refreshState();
            });
        });
        tbody.querySelectorAll("[data-inc-resolve]").forEach((btn) => {
            btn.addEventListener("click", async () => {
                await postJson(`/wsp/api/incidents/${btn.dataset.incResolve}/alert/`, { resolution_status: "resolved" });
                await refreshState();
            });
        });
        tbody.querySelectorAll("[data-ext-escalate]").forEach((btn) => {
            btn.addEventListener("click", async () => {
                await postJson("/wsp/api/incidents/", {
                    category: btn.dataset.extCat || "water_quality",
                    location_name: btn.dataset.extLoc || "Treatment Plant",
                    alert_zone: "red",
                    regulator_report_required: true,
                    description: `[Escalated ${btn.dataset.extEscalate}] ${btn.dataset.extDesc || ""}`,
                    steps_taken: "Escalated from cross-app Non-Compliance tracker to QAM, PM, TWC.",
                });
                showToast("Escalated cross-app noncompliance to WSP Alert channels.");
                await refreshState();
            });
        });
    }

    function renderChemicalsAndFlow() {
        const ops = STATE.ops_state;
        const woBody = document.querySelector("#workOrdersTable tbody");
        if (woBody) {
            woBody.innerHTML = (ops.work_orders || []).map((w) => `
                <tr>
                    <td><strong>${esc(w.work_order_no)}</strong></td>
                    <td>${esc(w.plant)}<br><small>${esc(w.season)}</small></td>
                    <td>${esc(w.chemical_label)}<br><small>${w.dose} mg/L @ ${w.flow} m3/hr (${w.purity}%)</small></td>
                    <td><strong>${w.corrected_kg_hr} kg/hr</strong><br><small>${w.corrected_kg_day} kg/day</small></td>
                    <td>${w.packs_per_day} ${esc(w.pack_unit)}</td>
                    <td><span class="wsp-pill wsp-pill--blue">${esc(w.stage_label)}</span></td>
                    <td>
                        <a href="${esc(w.sheet_url)}" target="_blank" class="wsp-btn wsp-btn--ghost py-1 px-2" style="font-size:0.7rem;">Sheet</a>
                        <button class="wsp-btn wsp-btn--emerald py-1 px-2" style="font-size:0.7rem;" data-wo-step="${w.id}" data-wo-stage="${esc(w.stage)}">Advance</button>
                    </td>
                </tr>
            `).join("");
            woBody.querySelectorAll("[data-wo-step]").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    const nextMap = { generated: "delegate", delegated: "operator_sign", mixed: "supervisor_verify", verified: "two_approve", closed: "two_approve" };
                    await postJson(`/wsp/api/work-orders/${btn.dataset.woStep}/transition/`, { action: nextMap[btn.dataset.woStage] || "operator_sign" });
                    await refreshState();
                });
            });
        }

        const fl = (ops.flow_logs || []).slice().reverse();
        makeChart("chartFlowCurve", {
            type: "line",
            data: {
                labels: fl.map((f) => `${f.date} ${f.hour}`),
                datasets: [
                    { label: "Actual Flow (L/hr)", data: fl.map((f) => f.flow_rate), borderColor: "#0284c7", fill: false },
                    { label: "Target (L/hr)", data: fl.map((f) => f.target_rate || f.flow_rate), borderColor: "#10b981", borderDash: [5, 5], fill: false },
                ],
            },
            options: { responsive: true, maintainAspectRatio: false },
        });

        const flBody = document.querySelector("#flowLogsTable tbody");
        if (flBody) {
            flBody.innerHTML = (ops.flow_logs || []).map((f) => `
                <tr>
                    <td>${esc(f.date)} ${esc(f.hour)}</td>
                    <td>${esc(f.plant)} (${esc(f.shift)})</td>
                    <td>${esc(f.chemical)}</td>
                    <td>${esc(f.method)}</td>
                    <td><strong>${f.flow_rate}</strong> / ${f.target_rate || "--"}</td>
                    <td><span class="wsp-pill wsp-pill--${f.confirmed ? "green" : "amber"}">${f.confirmed ? "Confirmed" : "Pending"}</span></td>
                </tr>
            `).join("");
        }
    }

    function renderLabWqiOshCt() {
        const ops = STATE.ops_state;
        const eqBody = document.querySelector("#equipTable tbody");
        if (eqBody) {
            eqBody.innerHTML = (ops.equipment_list || []).map((e) => `
                <tr>
                    <td><strong>${esc(e.name)}</strong></td>
                    <td>${esc(e.location)}</td>
                    <td>${esc(e.servicing_company || "--")}</td>
                    <td>${esc(e.next_calibration)}</td>
                    <td><span class="wsp-pill wsp-pill--${e.qac_failure || e.status !== "operational" ? "red" : "green"}">${esc(e.status_label)}</span></td>
                </tr>
            `).join("");
        }
        const stBody = document.querySelector("#stockTable tbody");
        if (stBody) {
            stBody.innerHTML = (ops.stock_list || []).map((s) => `
                <tr>
                    <td><strong>${esc(s.name)}</strong></td>
                    <td>${esc(s.location)}</td>
                    <td>${s.current} ${esc(s.unit)}</td>
                    <td>${s.ideal}</td>
                    <td><span class="wsp-pill wsp-pill--${s.low_stock ? "red" : "green"}">${s.low_stock ? "LOW STOCK" : "OK"}</span></td>
                </tr>
            `).join("");
        }

        const wqiBody = document.querySelector("#wqiTable tbody");
        if (wqiBody) {
            wqiBody.innerHTML = (ops.catchment_wqi || []).map((r) => `
                <tr>
                    <td><strong>${esc(r.catchment)}</strong></td>
                    <td>${esc(r.month)}</td>
                    <td>${r.ph}</td>
                    <td>${r.turbidity}</td>
                    <td>${r.iron}</td>
                    <td>${r.k_constant}</td>
                    <td><strong>${r.wqi_score}</strong></td>
                    <td><span class="wsp-pill wsp-pill--${r.wqi_score <= 25 ? "green" : r.wqi_score <= 50 ? "blue" : r.wqi_score <= 75 ? "amber" : "red"}">${esc(r.rating)}</span></td>
                </tr>
            `).join("");
        }

        const msdsGrid = document.getElementById("msdsCardsGrid");
        if (msdsGrid) {
            msdsGrid.innerHTML = (ops.msds_library || []).map((m) => `
                <div class="col-md-6">
                    <div class="border rounded p-2 h-100" style="font-size:0.78rem;">
                        <div class="d-flex justify-content-between"><strong>${esc(m.name)}</strong><span class="wsp-pill wsp-pill--red">${esc(m.un || m.code)}</span></div>
                        <div class="text-muted mb-1">${esc(m.hazard)}</div>
                        <div><strong>PPE:</strong> ${esc(m.ppe)}</div>
                        <div><strong>Handling:</strong> ${esc(m.handling)}</div>
                        <div><strong>First Aid:</strong> ${esc(m.first_aid)}</div>
                        <div><strong>Evacuation:</strong> ${esc(m.evacuation)}</div>
                    </div>
                </div>
            `).join("");
        }

        const oshBody = document.querySelector("#oshIncidentsTable tbody");
        if (oshBody) {
            oshBody.innerHTML = (ops.osh_incidents || []).map((o) => `
                <tr><td>${esc(o.date)}</td><td>${esc(o.facility)}</td><td>${esc(o.chemical)}</td><td>${esc(o.hazard)}</td><td><span class="wsp-pill wsp-pill--amber">${esc(o.severity)}</span></td></tr>
            `).join("");
        }
        const brBody = document.querySelector("#oshBriefingsTable tbody");
        if (brBody) {
            brBody.innerHTML = (ops.osh_briefings || []).map((b) => `
                <tr><td>${esc(b.shared_at)}</td><td>${esc(b.section)}</td><td>${esc(b.title)}</td></tr>
            `).join("");
        }

        const ct = ops.ct_profile || [];
        makeChart("chartCtProfile", {
            type: "line",
            data: {
                labels: ct.map((r) => `W${r.week}`),
                datasets: [
                    { label: "CT Calculated", data: ct.map((r) => r.ct_calc), borderColor: "#10b981", fill: false },
                    { label: "CT Required (EPA)", data: ct.map((r) => r.ct_req), borderColor: "#ef4444", borderDash: [4, 4], fill: false },
                ],
            },
            options: { responsive: true, maintainAspectRatio: false },
        });
    }

    function renderAll() {
        renderOverview();
        renderDevelopmentMatrix();
        renderImplementationSpider();
        renderVerification();
        renderIncidents();
        renderChemicalsAndFlow();
        renderLabWqiOshCt();
    }

    // ------------------------------------------------------------------
    // Event Bindings
    // ------------------------------------------------------------------
    function initializeSidebar() {
        const sidebar = document.getElementById("sidebar");
        const responsiveSidebar = window.matchMedia("(max-width: 992px)");

        if (!sidebar) return;

        sidebar.querySelectorAll(".wsp-nav-btn").forEach((item) => {
            const label = item.querySelector(".wsp-nav-btn-left")?.textContent.replace(/\s+/g, " ").trim();
            if (label) item.title = label;
        });

        const expand = () => document.body.classList.add("wsp-sidebar-expanded");
        const collapseWhenIdle = () => {
            if (sidebar.matches(":hover") || sidebar.matches(":focus-visible") || sidebar.querySelector(":focus-visible")) return;
            document.body.classList.remove("wsp-sidebar-expanded");
        };

        document.body.classList.remove("wsp-sidebar-expanded");
        sidebar.addEventListener("mouseenter", expand);
        sidebar.addEventListener("mouseleave", collapseWhenIdle);
        sidebar.addEventListener("focusin", expand);
        sidebar.addEventListener("focusout", () => requestAnimationFrame(collapseWhenIdle));

        responsiveSidebar.addEventListener("change", () => {
            if (sidebar.matches(":hover") || sidebar.matches(":focus-visible") || sidebar.querySelector(":focus-visible")) {
                expand();
            } else {
                document.body.classList.remove("wsp-sidebar-expanded");
            }
        });
    }

    document.addEventListener("DOMContentLoaded", () => {
        initializeAssessmentBarToggle();
        initializeSidebar();

        const el = document.getElementById("wsp-initial-payload");
        if (!el) return;
        STATE = JSON.parse(el.textContent);

        populateDepartmentUnits();
        populateComplianceLocations();
        renderAll();

        document.querySelectorAll("[data-wsp-kpi-card]").forEach((card) => {
            card.addEventListener("click", () => renderKpiDetails(card.dataset.wspKpiCard, card));
        });
        const kpiDialog = document.getElementById("wspKpiDetails");
        document.querySelector("[data-wsp-kpi-close]")?.addEventListener("click", () => {
            if (kpiDialog && typeof kpiDialog.close === "function") kpiDialog.close();
            else kpiDialog?.removeAttribute("open");
        });
        kpiDialog?.addEventListener("close", () => {
            document.querySelectorAll("[data-wsp-kpi-card]").forEach((card) => card.setAttribute("aria-expanded", "false"));
        });
        kpiDialog?.addEventListener("click", (event) => {
            if (event.target !== kpiDialog) return;
            if (typeof kpiDialog.close === "function") kpiDialog.close();
            else kpiDialog.removeAttribute("open");
        });
        window.addEventListener("themeChanged", refreshChartThemes);

        document.getElementById("hdrDepartment")?.addEventListener("change", populateDepartmentUnits);
        document.getElementById("compGroup")?.addEventListener("change", populateComplianceLocations);
        document.getElementById("hdrPhase")?.addEventListener("change", (e) => {
            const lbl = e.target.options[e.target.selectedIndex].text;
            const pill = document.getElementById("wspActivePhasePill");
            if (pill) pill.textContent = `Phase: ${lbl}`;
            const map = { development: "panel-development", implementation: "panel-implementation", verification: "panel-verification", repository: "panel-models" };
            if (map[e.target.value]) switchPanel(map[e.target.value]);
        });

        document.querySelectorAll("[data-wsp-nav]").forEach((btn) => {
            btn.addEventListener("click", () => switchPanel(btn.dataset.wspNav));
        });

        document.getElementById("wspSidebarFilter")?.addEventListener("input", (e) => {
            const q = e.target.value.toLowerCase();
            document.querySelectorAll(".wsp-sidebar .wsp-nav-btn").forEach((b) => {
                b.style.display = b.textContent.toLowerCase().includes(q) ? "" : "none";
            });
        });

        document.getElementById("wspRefreshBtn")?.addEventListener("click", refreshState);

        function copySurveyUrl() {
            const url = STATE.ops_state.customer_survey_share_url;
            if (navigator.clipboard && url) {
                navigator.clipboard.writeText(url);
                showToast("Copied Customer Survey link to clipboard: " + url);
            }
        }
        document.getElementById("wspCopySurveyLinkBtn")?.addEventListener("click", copySurveyUrl);
        document.getElementById("copySurveyInputBtn")?.addEventListener("click", copySurveyUrl);

        // Live FRC/pH Threshold Check
        document.getElementById("runThresholdEvalBtn")?.addEventListener("click", async () => {
            const res = await postJson("/wsp/api/threshold-check/", {
                parameter: document.getElementById("evalParam").value,
                value: document.getElementById("evalVal").value,
            });
            const ev = res.evaluation;
            const box = document.getElementById("evalResultBox");
            if (box) {
                box.style.borderColor = ev.color;
                box.innerHTML = `
                    <strong style="color:${ev.color};">${esc(ev.label)}</strong><br>
                    <strong>Regulator Report:</strong> ${ev.regulator_report ? "YES (Mandatory)" : "No"} |
                    <strong>Timeline:</strong> ${esc(ev.internal_report_timeline)}<br>
                    <strong>Action:</strong> ${esc(ev.internal_action)}<br>
                    <strong>Alerts To:</strong> ${esc((ev.recipients || []).join(", ") || "Routine")} (Escalation: ${esc((ev.escalation || []).join(", ") || "None")})
                `;
            }
        });

        document.getElementById("submitIncidentBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/incidents/", {
                category: document.getElementById("incCat").value,
                facility_type: document.getElementById("incFac").value,
                location_name: document.getElementById("incLoc").value,
                occurrence_date: document.getElementById("incDate").value || null,
                parameter_name: document.getElementById("incParam").value,
                measured_value: document.getElementById("incVal").value,
                description: document.getElementById("incDesc").value || "Field WSP incident logged",
                impact_summary: document.getElementById("incImpact").value,
                steps_taken: document.getElementById("incSteps").value,
                alert_recipients: document.getElementById("incRecip").value,
            });
            showToast("Incident logged and stakeholder alerts evaluated.");
            await refreshState();
        });

        document.getElementById("pullLabDoseBtn")?.addEventListener("click", () => {
            const chem = document.getElementById("chemType").value;
            const d = STATE.ops_state.latest_lab_doses;
            if (chem === "powder_chlorine") {
                document.getElementById("chemDose").value = d.chlorine_dose_mg_l;
                document.getElementById("chemPurity").value = 65;
            } else if (chem === "soda_ash") {
                document.getElementById("chemDose").value = d.ph_adj_ml;
                document.getElementById("chemPurity").value = 98;
            } else {
                document.getElementById("chemDose").value = d.alum_dose_mg_l;
                document.getElementById("chemPurity").value = chem === "pac" ? 30 : 17;
            }
            showToast("Populated latest lab test optimum dose.");
        });

        document.getElementById("generateWoBtn")?.addEventListener("click", async () => {
            const res = await postJson("/wsp/api/chemical-calculator/", {
                chemical_type: document.getElementById("chemType").value,
                treatment_plant_name: document.getElementById("chemPlant").value,
                plant_phase: document.getElementById("chemPhase").value,
                season: document.getElementById("chemSeason").value,
                optimum_dose_mg_l: document.getElementById("chemDose").value,
                plant_flow_m3_hr: document.getElementById("chemFlow").value,
                purity_percent: document.getElementById("chemPurity").value,
                assigned_operator_name: document.getElementById("chemOperator").value,
                create_work_order: true,
            });
            const c = res.calculation;
            document.getElementById("chemCalcPreview").innerHTML = `
                <strong>Work Order ${esc(c.work_order_no)} Created</strong><br>
                Theoretical: <strong>${c.theoretical_kg_hr} kg/hr</strong> &rarr; Purity-Corrected: <strong>${c.corrected_kg_hr} kg/hr</strong> (${c.corrected_kg_day} kg/day)<br>
                Issue Stock: <strong>${c.packs_per_day} ${esc(c.pack_unit)}/day</strong> | <a href="${esc(c.sheet_url)}" target="_blank">Open Printable Delegation Sheet</a>
            `;
            await refreshState();
        });

        document.getElementById("saveFlowLogBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/flow-logs/", {
                treatment_plant_name: document.getElementById("flPlant").value,
                chemical_type: document.getElementById("flChem").value,
                shift_name: document.getElementById("flShift").value,
                hour_slot: document.getElementById("flHour").value,
                measurement_method: document.getElementById("flMethod").value,
                flow_rate_l_hr: document.getElementById("flRate").value,
                target_rate_l_hr: document.getElementById("flTarget").value,
                supervisor_confirmed: document.getElementById("flConf").value === "true",
            });
            showToast("Hourly chemical flow logged.");
            await refreshState();
        });

        document.getElementById("emailShiftFlowBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/flow-logs/email-shift-report/", {
                treatment_plant_name: document.getElementById("flPlant").value,
                shift_name: document.getElementById("flShift").value,
            });
            showToast("Shift chemical flow summary dispatched via Email & Alerts.");
        });

        document.getElementById("saveEquipBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/lab-status/", {
                kind: "equipment",
                equipment_name: document.getElementById("eqName").value || "Turbidimeter",
                current_lab_location: document.getElementById("eqLoc").value,
                servicing_company: document.getElementById("eqVendor").value,
                next_calibration_date: document.getElementById("eqCalDate").value || null,
                status: document.getElementById("eqStatus").value,
                movement_history: document.getElementById("eqMove").value,
                qac_failure_flag: document.getElementById("eqStatus").value === "out_of_service",
            });
            await refreshState();
        });

        document.getElementById("saveStockBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/lab-status/", {
                kind: "stock",
                chemical_name: document.getElementById("stName").value || "DPD Reagent",
                lab_location: document.getElementById("stLoc").value,
                current_count: document.getElementById("stCurr").value,
                ideal_count: document.getElementById("stIdeal").value,
            });
            await refreshState();
        });

        document.getElementById("runLabAlertsBtn")?.addEventListener("click", async () => {
            const res = await postJson("/wsp/api/lab-status/", { kind: "alert_check" });
            showToast("Lab alerts scanned: " + JSON.stringify(res.alert_summary));
        });

        document.getElementById("saveWqiBtn")?.addEventListener("click", async () => {
            const res = await postJson("/wsp/api/catchment-wqi/", {
                catchment_name: document.getElementById("wqiCatch").value,
                month: document.getElementById("wqiMonth").value || null,
                ph: document.getElementById("wqiPh").value,
                turbidity: document.getElementById("wqiTurb").value,
                ecoli: document.getElementById("wqiEcoli").value,
                tds: document.getElementById("wqiTds").value,
                iron: document.getElementById("wqiFe").value,
                manganese: document.getElementById("wqiMn").value,
                nitrate: document.getElementById("wqiNo3").value,
                dissolved_oxygen: document.getElementById("wqiDo").value,
            });
            showToast(`WQI Computed: ${res.wqi.wqi_score} (${res.wqi.rating})`);
            await refreshState();
        });

        document.getElementById("saveOshBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/osh/", {
                kind: "incident",
                facility_name: document.getElementById("oshFac").value,
                chemical_involved: document.getElementById("oshChem").value,
                severity: document.getElementById("oshSev").value,
                injury_or_hazard: document.getElementById("oshHazard").value || "Chemical safety observation",
            });
            showToast("OSH Incident logged & safety alert sent.");
            await refreshState();
        });

        document.getElementById("shareBriefingBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/osh/", {
                kind: "briefing",
                title: document.getElementById("brTitle").value,
                target_section: document.getElementById("brSection").value,
                summary: document.getElementById("brSummary").value,
            });
            showToast("OSH Briefing shared with Section Head.");
            await refreshState();
        });

        document.getElementById("saveCtBtn")?.addEventListener("click", async () => {
            const res = await postJson("/wsp/api/disinfection-ct/", {
                treatment_plant_name: document.getElementById("ctPlant").value,
                week_number: document.getElementById("ctWeek").value,
                option_mode: document.getElementById("ctMode").value,
                min_cl2_mg_l: document.getElementById("ctCl2").value,
                max_ph: document.getElementById("ctPh").value,
                min_temp_c: document.getElementById("ctTemp").value,
                reservoir_volume_m3: document.getElementById("ctVol").value,
                peak_flow_m3_min: document.getElementById("ctFlow").value,
                baffling_factor: document.getElementById("ctBf").value,
            });
            showToast(`Week CT: Calc ${res.ct.ct_calculated} vs Req ${res.ct.ct_required} (${res.ct.status})`);
            await refreshState();
        });

        document.getElementById("sendWeeklyOptReminderBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/optimization-reminder/", {});
            showToast("Weekly Process Optimization Chemist reminder sent.");
        });

        document.getElementById("postCcpBtn")?.addEventListener("click", async () => {
            const res = await postJson("/wsp/api/ccp-readings/", {
                plant_name: document.getElementById("hdrOperationalUnit").value || "Ngethu",
                parameter_name: document.getElementById("ccpParam").value,
                measured_value: document.getElementById("ccpVal").value,
                unit: document.getElementById("ccpUnit").value,
                source_tag: document.getElementById("ccpSrc").value,
            });
            showToast(`CCP telemetry recorded (Status: ${res.status})`);
            await refreshState();
        });

        async function saveAssessment(phase, extra) {
            const payload = {
                phase,
                unit_category: document.getElementById("hdrUnitCategory").value,
                department: document.getElementById("hdrDepartment").value,
                operational_unit_name: document.getElementById("hdrOperationalUnit").value,
                station_head_name: document.getElementById("hdrStationHead").value,
                business_process_owner: document.getElementById("hdrProcessOwner").value,
                period_from: document.getElementById("hdrPeriodFrom").value || null,
                period_to: document.getElementById("hdrPeriodTo").value || null,
                ...extra,
            };
            const res = await postJson("/wsp/api/assessments/", payload);
            showToast(`Saved ${phase} assessment (${res.total_score}%)`);
            await refreshState();
        }

        document.getElementById("wspSaveRepoHeaderBtn")?.addEventListener("click", () => {
            saveAssessment(document.getElementById("hdrPhase").value, { matrix_responses: DEV_RESPONSES });
        });
        document.getElementById("saveDevMatrixBtn")?.addEventListener("click", () => {
            saveAssessment("development", { matrix_responses: DEV_RESPONSES });
        });
        ["impStakePct","impJarPct","impPhPct","impClPct","impProdPct","impEquipPct","impShortPct","impSopPct"].forEach((id) => {
            document.getElementById(id)?.addEventListener("input", renderImplementationSpider);
        });
        document.getElementById("saveImpBtn")?.addEventListener("click", () => {
            saveAssessment("implementation", {
                implementation_data: {
                    stakeholder_pct: document.getElementById("impStakePct").value,
                    jar_test_pct: document.getElementById("impJarPct").value,
                    ph_adj_pct: document.getElementById("impPhPct").value,
                    cl_demand_pct: document.getElementById("impClPct").value,
                    production_efficiency_pct: document.getElementById("impProdPct").value,
                    equipment_readiness_pct: document.getElementById("impEquipPct").value,
                    short_term_improvement_pct: document.getElementById("impShortPct").value,
                    sop_erp_pct: document.getElementById("impSopPct").value,
                },
            });
        });

        document.getElementById("saveSanitaryBtn")?.addEventListener("click", async () => {
            const sel = document.getElementById("sanFacility");
            const opt = sel.options[sel.selectedIndex];
            const res = await postJson("/wsp/api/sanitary-survey/", {
                facility_name: sel.value,
                facility_code: opt.dataset.code,
                facility_category: opt.dataset.cat,
                latitude: opt.dataset.lat,
                longitude: opt.dataset.lon,
                survey_year: document.getElementById("sanYear").value,
                score: document.getElementById("sanScore").value,
                findings: document.getElementById("sanFindings").value,
            });
            showToast(`Sanitary Survey saved: ${res.band.label}`);
            await refreshState();
        });

        document.getElementById("saveComplianceBtn")?.addEventListener("click", async () => {
            const res = await postJson("/wsp/api/compliance-monitoring/", {
                location_group: document.getElementById("compGroup").value,
                location_name: document.getElementById("compLocation").value,
                year: document.getElementById("compYear").value,
                quarter: document.getElementById("compQuarter").value,
                ecoli: document.getElementById("cmpEcoli").value,
                total_coliforms: document.getElementById("cmpColiform").value,
                ph: document.getElementById("cmpPh").value,
                do: document.getElementById("cmpDo").value,
                alkalinity: document.getElementById("cmpAlk").value,
                total_hardness: document.getElementById("cmpHard").value,
                iron: document.getElementById("cmpFe").value,
                manganese: document.getElementById("cmpMn").value,
                lead: document.getElementById("cmpPb").value,
                mercury: document.getElementById("cmpHg").value,
                aluminium: document.getElementById("cmpAl").value,
            });
            showToast(`Compliance saved: ${res.metrics.compliance_pct}%`);
            await refreshState();
        });

        document.getElementById("saveComplaintBtn")?.addEventListener("click", async () => {
            await postJson("/wsp/api/complaints/", {
                period_label: document.getElementById("cmpPeriod").value,
                region: document.getElementById("cmpRegion").value,
                nature_of_complaint: document.getElementById("cmpNature").value || "Water quality inquiry",
                findings_overview: document.getElementById("cmpFindings").value,
                resampling_needed: document.getElementById("cmpResample").value,
                recommendation_to_rtc: document.getElementById("cmpRec").value,
            });
            showToast("Complaint recorded in Verification Tracker.");
            await refreshState();
        });
    });
})();
