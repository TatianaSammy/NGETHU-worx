(function () {
    "use strict";

    function initializeTopbarToggle() {
        const toggle = document.getElementById("ca-filter-toggle");
        const topbar = document.getElementById("ca-context-topbar");
        if (!toggle || !topbar) return;
        const dashboardBars = Array.from(document.querySelectorAll("[data-ca-toggle-bar]"));
        const storageKey = "ca-dashboard-bars-expanded";

        const setExpanded = (expanded) => {
            topbar.hidden = !expanded;
            dashboardBars.forEach((bar) => {
                bar.hidden = !expanded;
            });
            toggle.setAttribute("aria-expanded", String(expanded));
            toggle.setAttribute("aria-label", expanded ? "Hide Chemical Analysis dashboard bars" : "Show Chemical Analysis dashboard bars");
            toggle.title = expanded ? "Hide Chemical Analysis dashboard bars" : "Show Chemical Analysis dashboard bars";
            const icon = toggle.querySelector("i");
            if (icon) icon.className = expanded ? "fas fa-minus" : "fas fa-plus";
        };

        try {
            const storedState = window.sessionStorage.getItem(storageKey) ?? window.sessionStorage.getItem("ca-context-topbar-expanded");
            setExpanded(storedState !== "false");
        } catch (error) {
            setExpanded(true);
        }

        toggle.addEventListener("click", function () {
            const expanded = toggle.getAttribute("aria-expanded") !== "true";
            setExpanded(expanded);
            try {
                window.sessionStorage.setItem(storageKey, String(expanded));
            } catch (error) {
                // Browser storage is optional.
            }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initializeTopbarToggle, { once: true });
    } else {
        initializeTopbarToggle();
    }
})();
