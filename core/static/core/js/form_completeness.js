/**
 * NCWSCwaterLAB - Cross-App Form Completeness Gate & Missed-Field Highlighter
 *
 * Ensures every submission / workflow-stage form across all apps:
 * 1. Keeps submit buttons deactivated (disabled) until all required fields
 *    and option groups are filled.
 * 2. Keeps Cancel / Back / Close / Dismiss actions always active.
 * 3. Highlights any skipped or missed required fields in red and focuses
 *    the first incomplete control when advancing is attempted.
 */
(() => {
    "use strict";

    if (window.QADFormCompleteness) return;

    const CANCEL_SELECTOR = [
        "a",
        "[data-qad-cancel]",
        "[data-bs-dismiss]",
        "[data-dismiss]",
        "[data-close]",
        "[data-ca-assignment-close]",
        "[data-ph-close-reading]",
        "[data-alumina-modal-close]",
        '[data-inspection-go="committee"]',
    ].join(",");

    const CANCEL_TEXT_RE = /^\s*(cancel|close|back|dismiss|reset|previous|history|return)\b/i;

    function isCancelOrUtility(el) {
        if (!el) return true;
        if (el.matches(CANCEL_SELECTOR)) return true;
        if (el.tagName === "BUTTON" && (el.type === "button" || el.type === "reset")) {
            return !el.hasAttribute("data-next-stage") && el.dataset.inspectionGo !== "sampling";
        }
        const label = (el.textContent || el.value || "").trim();
        return CANCEL_TEXT_RE.test(label);
    }

    function isHiddenContainer(el) {
        let cur = el;
        while (cur && cur.nodeType === 1) {
            if (cur.tagName === "FORM") break;
            if (cur.hasAttribute("hidden")) {
                // Multi-stage tab panels remain part of full-form submission gating
                // unless we are only evaluating a single visible tab.
                if (!cur.hasAttribute("data-inspection-tab-panel") && cur.getAttribute("role") !== "tabpanel") {
                    return true;
                }
            }
            const style = cur.style;
            if (style && style.display === "none") return true;
            cur = cur.parentElement;
        }
        return false;
    }

    function isFieldRequired(el) {
        if (!el || el.disabled) return false;
        const type = (el.type || "").toLowerCase();
        if (type === "hidden" || type === "submit" || type === "button" || type === "reset") return false;
        if (isHiddenContainer(el)) return false;
        const groupRequired =
            type === "radio" &&
            el.closest('[role="radiogroup"][data-required="true"], .ca-recv-check-options');
        return Boolean(
            el.required ||
            el.getAttribute("aria-required") === "true" ||
            el.getAttribute("data-required") === "true" ||
            groupRequired
        );
    }

    function findContainer(el) {
        return (
            el.closest(".ca-recv-check-row") ||
            el.closest(".ca-workflow-field") ||
            el.closest(".ca-field-wrap") ||
            el.closest(".form-group") ||
            el.closest("[data-field]") ||
            el.closest(".mb-3") ||
            el.closest("fieldset") ||
            el.parentElement
        );
    }

    function collectUnits(form, scopeRoot) {
        const root = scopeRoot || form;
        const controls = Array.from(root.querySelectorAll("input, select, textarea"));
        const units = [];
        const radioGroups = new Map();
        const checkboxGroups = new Map();

        controls.forEach((ctrl) => {
            if (!isFieldRequired(ctrl)) return;
            const type = (ctrl.type || "").toLowerCase();
            if (type === "radio" && ctrl.name) {
                let group = radioGroups.get(ctrl.name);
                if (!group) {
                    const siblings = Array.from(root.querySelectorAll(`input[type="radio"][name="${CSS.escape(ctrl.name)}"]`))
                        .filter((r) => !r.disabled);
                    group = {
                        kind: "radio",
                        name: ctrl.name,
                        controls: siblings,
                        primary: siblings[0] || ctrl,
                        container: findContainer(siblings[0] || ctrl),
                    };
                    radioGroups.set(ctrl.name, group);
                    units.push(group);
                }
                return;
            }
            if (type === "checkbox" && ctrl.name) {
                const sameName = Array.from(root.querySelectorAll(`input[type="checkbox"][name="${CSS.escape(ctrl.name)}"]`))
                    .filter((c) => !c.disabled);
                if (sameName.length > 1) {
                    if (!checkboxGroups.has(ctrl.name)) {
                        const group = {
                            kind: "checkbox-group",
                            name: ctrl.name,
                            controls: sameName,
                            primary: sameName[0] || ctrl,
                            container: findContainer(sameName[0] || ctrl),
                        };
                        checkboxGroups.set(ctrl.name, group);
                        units.push(group);
                    }
                    return;
                }
            }
            units.push({
                kind: type || ctrl.tagName.toLowerCase(),
                name: ctrl.name || ctrl.id || "",
                controls: [ctrl],
                primary: ctrl,
                container: findContainer(ctrl),
            });
        });

        return units;
    }

    function isUnitComplete(unit) {
        if (unit.kind === "radio" || unit.kind === "checkbox-group") {
            return unit.controls.some((item) => item.checked);
        }
        const ctrl = unit.primary;
        if (!ctrl) return true;
        if (unit.kind === "checkbox") {
            return Boolean(ctrl.checked);
        }
        if (unit.kind === "file") {
            const container = unit.container;
            const hasExisting = Boolean(
                ctrl.dataset.existingFile === "true" ||
                (container && container.querySelector(".file-preview, .ca-report-review__existing-evidence"))
            );
            return Boolean((ctrl.files && ctrl.files.length > 0) || hasExisting);
        }
        if (ctrl.tagName === "SELECT" && ctrl.multiple) {
            return ctrl.selectedOptions && ctrl.selectedOptions.length > 0;
        }
        const raw = String(ctrl.value || "").trim();
        if (!raw.length) return false;
        if (typeof ctrl.checkValidity === "function" && !ctrl.checkValidity()) {
            return false;
        }
        return true;
    }

    function setUnitMissing(unit, isMissing) {
        const container = unit.container;
        unit.controls.forEach((ctrl) => {
            if (isMissing) {
                ctrl.classList.add("qad-control-missing");
                ctrl.setAttribute("aria-invalid", "true");
            } else {
                ctrl.classList.remove("qad-control-missing");
                if (ctrl.getAttribute("aria-invalid") === "true") {
                    ctrl.removeAttribute("aria-invalid");
                }
            }
        });
        if (!container) return;

        container.classList.toggle("qad-field-missing", isMissing);
        let msgEl = container.querySelector(":scope > .qad-missing-msg");
        if (isMissing) {
            const hasExistingError = Boolean(
                container.querySelector(".ca-field-errors, .ca-field-error, .invalid-feedback, .errorlist")
            );
            if (!msgEl && !hasExistingError) {
                msgEl = document.createElement("span");
                msgEl.className = "qad-missing-msg";
                msgEl.setAttribute("role", "alert");
                msgEl.innerHTML =
                    '<i class="fa-solid fa-circle-exclamation" aria-hidden="true"></i> ' +
                    (unit.kind === "radio" ? "Select an option to continue." : "This required field is incomplete.");
                container.appendChild(msgEl);
            }
        } else if (msgEl) {
            msgEl.remove();
        }
    }

    function getSubmitButtons(form) {
        return Array.from(
            form.querySelectorAll('button[type="submit"], button:not([type]), input[type="submit"]')
        ).filter((btn) => !isCancelOrUtility(btn));
    }

    function ensureBanner(form) {
        let banner = form.querySelector(":scope > .qad-form-gate-banner, .ca-advanced-form__footer + .qad-form-gate-banner");
        if (banner) return banner;
        const footer =
            form.querySelector(".ca-advanced-form__footer") ||
            form.querySelector(".ca-modal-footer") ||
            form.querySelector(".ca-assignment-actions") ||
            form.querySelector(".form-actions") ||
            form.querySelector(".result-entry__footer");
        if (!footer || !footer.parentElement) return null;
        banner = document.createElement("div");
        banner.className = "qad-form-gate-banner";
        banner.setAttribute("role", "status");
        banner.setAttribute("aria-live", "polite");
        banner.hidden = true;
        footer.parentElement.insertBefore(banner, footer);
        return banner;
    }

    function enhanceForm(form) {
        if (!form || form.dataset.qadCompletenessBound === "true") return;
        const method = (form.getAttribute("method") || (form.hasAttribute("hx-post") ? "post" : "get")).toLowerCase();
        if (method !== "post") return;
        if (form.dataset.skipCompletenessGate === "true") return;

        const unitsInitial = collectUnits(form);
        if (unitsInitial.length === 0) return;

        form.dataset.qadCompletenessBound = "true";

        const submitButtons = getSubmitButtons(form);
        submitButtons.forEach((btn) => {
            if (
                btn.disabled &&
                !btn.hasAttribute("data-checklist-submit") &&
                !btn.hasAttribute("data-qad-managed")
            ) {
                btn.dataset.qadDomainDisabled = "true";
            }
        });

        const banner = ensureBanner(form);

        const syncState = () => {
            const units = collectUnits(form);
            const missing = [];
            units.forEach((unit) => {
                const ok = isUnitComplete(unit);
                if (ok) {
                    setUnitMissing(unit, false);
                } else {
                    missing.push(unit);
                }
            });

            const allComplete = missing.length === 0;
            const activeButtons = getSubmitButtons(form);
            activeButtons.forEach((btn) => {
                const customDomainBtn =
                    btn.hasAttribute("data-inspection-submit") ||
                    btn.hasAttribute("data-qa-submit") ||
                    btn.hasAttribute("data-ph-final-submit") ||
                    btn.hasAttribute("data-alumina-final-submit") ||
                    btn.dataset.qadDomainDisabled === "true";

                if (!allComplete) {
                    btn.disabled = true;
                    btn.setAttribute("aria-disabled", "true");
                    btn.dataset.qadFormLocked = "true";
                } else if (!customDomainBtn) {
                    btn.disabled = false;
                    btn.removeAttribute("disabled");
                    btn.setAttribute("aria-disabled", "false");
                    delete btn.dataset.qadFormLocked;
                }
            });

            // Keep Cancel / Back controls strictly active
            form.querySelectorAll(CANCEL_SELECTOR).forEach((ctrl) => {
                if (ctrl.tagName === "BUTTON" && isCancelOrUtility(ctrl)) {
                    ctrl.disabled = false;
                    ctrl.setAttribute("aria-disabled", "false");
                }
            });

            if (banner) {
                const anyVisibleErrors = units.some((u) => u.container && u.container.classList.contains("qad-field-missing"));
                if (!allComplete && anyVisibleErrors) {
                    banner.innerHTML =
                        `<i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ` +
                        `<span>Complete all highlighted required fields (${missing.length} remaining) before continuing.</span>`;
                    banner.hidden = false;
                } else {
                    banner.hidden = true;
                }
            }
            return { units, missing, allComplete };
        };

        const highlightMissed = (scopePanel) => {
            const units = collectUnits(form, scopePanel || form);
            let firstMissing = null;
            units.forEach((unit) => {
                const ok = isUnitComplete(unit);
                setUnitMissing(unit, !ok);
                if (!ok && !firstMissing) {
                    firstMissing = unit;
                }
            });
            syncState();
            if (firstMissing) {
                const targetEl = firstMissing.container || firstMissing.primary;
                if (targetEl && typeof targetEl.scrollIntoView === "function") {
                    targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
                }
                if (firstMissing.primary && typeof firstMissing.primary.focus === "function") {
                    try { firstMissing.primary.focus({ preventScroll: true }); } catch (_) {}
                }
            }
            return firstMissing;
        };

        const markSkippedPreceding = (activeControl) => {
            const units = collectUnits(form);
            const activeIndex = units.findIndex((u) => u.controls.includes(activeControl));
            if (activeIndex <= 0) return;
            for (let i = 0; i < activeIndex; i += 1) {
                if (!isUnitComplete(units[i])) {
                    setUnitMissing(units[i], true);
                }
            }
        };

        form.addEventListener("input", (event) => {
            const target = event.target;
            if (target && target.matches("input, select, textarea")) {
                markSkippedPreceding(target);
            }
            syncState();
        });

        form.addEventListener("change", (event) => {
            const target = event.target;
            if (target && target.matches("input, select, textarea")) {
                markSkippedPreceding(target);
            }
            syncState();
        });

        form.addEventListener("focusout", (event) => {
            const target = event.target;
            if (!target || !isFieldRequired(target)) return;
            const units = collectUnits(form);
            const unit = units.find((u) => u.controls.includes(target));
            if (unit && !isUnitComplete(unit)) {
                setUnitMissing(unit, true);
                syncState();
            }
        });

        // Clicking an incomplete disabled submit area highlights missed fields immediately.
        const actionContainers = form.querySelectorAll(
            ".ca-form-actions, .ca-modal-footer, .ca-assignment-actions, .ca-inspection-step-actions, .form-actions"
        );
        actionContainers.forEach((box) => {
            box.addEventListener("click", (event) => {
                if (event.target.closest(CANCEL_SELECTOR) && isCancelOrUtility(event.target.closest(CANCEL_SELECTOR))) {
                    return;
                }
                const nextBtn = event.target.closest('[data-inspection-go="sampling"], [data-next-stage]');
                if (nextBtn) {
                    const panel = nextBtn.closest("[data-inspection-tab-panel]");
                    if (highlightMissed(panel)) {
                        event.preventDefault();
                        event.stopImmediatePropagation();
                    }
                    return;
                }
                const { allComplete } = syncState();
                if (!allComplete) {
                    highlightMissed(form);
                }
            });
        });

        form.addEventListener("submit", (event) => {
            const firstMissing = highlightMissed(form);
            if (firstMissing) {
                event.preventDefault();
                event.stopImmediatePropagation();
            }
        }, true);

        syncState();
        // Ensure any server-rendered field errors are immediately highlighted in red.
        collectUnits(form).forEach((unit) => {
            if (
                unit.container &&
                unit.container.querySelector(".ca-field-errors, .ca-field-error, .errorlist, .invalid-feedback")
            ) {
                setUnitMissing(unit, true);
            }
        });
        form._qadSyncCompleteness = syncState;
        form._qadHighlightMissed = highlightMissed;
    }

    function initAll(root) {
        const container = root || document;
        container.querySelectorAll("form").forEach(enhanceForm);
    }

    window.QADFormCompleteness = {
        initAll,
        refresh(form) {
            if (form && typeof form._qadSyncCompleteness === "function") {
                return form._qadSyncCompleteness();
            }
            if (form) enhanceForm(form);
            return null;
        },
        highlightMissed(form, panel) {
            if (form && typeof form._qadHighlightMissed === "function") {
                return form._qadHighlightMissed(panel);
            }
            return null;
        },
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", () => initAll(document));
    } else {
        initAll(document);
    }

    document.addEventListener("htmx:afterSwap", (event) => {
        initAll(event.target || document);
    });
    document.addEventListener("htmx:afterSettle", (event) => {
        initAll(event.target || document);
    });
})();
