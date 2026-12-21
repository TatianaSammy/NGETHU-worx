(function () {
    "use strict";

    function initializeTopbarToggle() {
        const toggle = document.getElementById("ca-filter-toggle");
        const topbar = document.getElementById("ca-context-topbar");
        if (!toggle || !topbar) return;

        const setExpanded = (expanded) => {
            topbar.hidden = !expanded;
            toggle.setAttribute("aria-expanded", String(expanded));
            toggle.setAttribute("aria-label", expanded ? "Hide Chemical Analysis top bar" : "Show Chemical Analysis top bar");
            toggle.title = expanded ? "Hide Chemical Analysis top bar" : "Show Chemical Analysis top bar";
            const icon = toggle.querySelector("i");
            if (icon) icon.className = expanded ? "fas fa-minus" : "fas fa-plus";
        };

        try {
            setExpanded(window.sessionStorage.getItem("ca-context-topbar-expanded") !== "false");
        } catch (error) {
            setExpanded(true);
        }

        toggle.addEventListener("click", function () {
            const expanded = toggle.getAttribute("aria-expanded") !== "true";
            setExpanded(expanded);
            try {
                window.sessionStorage.setItem("ca-context-topbar-expanded", String(expanded));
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
