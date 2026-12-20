(function () {
    "use strict";

    const sidebar = document.getElementById("qcaSidebar");
    const backdrop = document.getElementById("qcaSidebarBackdrop");
    const toggle = document.getElementById("qcaSidebarToggle");
    const closeButton = document.getElementById("qcaSidebarClose");
    const pageContent = document.getElementById("main-dashboard");
    const mobileSidebar = window.matchMedia("(max-width: 760px)");

    if (!sidebar || !backdrop || !toggle || !closeButton) return;

    function setOpen(open, returnFocus = true) {
        if (!mobileSidebar.matches) {
            syncViewport();
            return;
        }
        sidebar.classList.toggle("is-open", open);
        backdrop.hidden = !open;
        backdrop.classList.toggle("is-visible", open);
        sidebar.setAttribute("aria-hidden", String(!open));
        sidebar.inert = !open;
        if (pageContent) pageContent.inert = open;
        toggle.setAttribute("aria-expanded", String(open));
        toggle.setAttribute("aria-label", open ? "Close navigation" : "Open navigation");
        toggle.setAttribute("title", open ? "Close navigation" : "Open navigation");
        document.body.classList.toggle("qca-navigation-open", open);

        if (open) {
            closeButton.focus();
        } else if (returnFocus) {
            toggle.focus();
        }
    }

    function syncViewport() {
        if (mobileSidebar.matches) {
            setOpen(false, false);
            return;
        }

        sidebar.classList.remove("is-open");
        backdrop.hidden = true;
        backdrop.classList.remove("is-visible");
        sidebar.setAttribute("aria-hidden", "false");
        sidebar.inert = false;
        if (pageContent) pageContent.inert = false;
        toggle.setAttribute("aria-expanded", "false");
        toggle.setAttribute("aria-label", "Open navigation");
        toggle.setAttribute("title", "Open navigation");
        document.body.classList.remove("qca-navigation-open");
    }

    toggle.addEventListener("click", function () {
        if (!mobileSidebar.matches) return;
        setOpen(toggle.getAttribute("aria-expanded") !== "true");
    });
    closeButton.addEventListener("click", function () {
        setOpen(false);
    });
    backdrop.addEventListener("click", function () {
        setOpen(false);
    });
    sidebar.addEventListener("click", function (event) {
        if (mobileSidebar.matches && event.target.closest("a")) setOpen(false);
    });
    sidebar.addEventListener("keydown", function (event) {
        if (!mobileSidebar.matches || toggle.getAttribute("aria-expanded") !== "true" || event.key !== "Tab") return;
        const focusable = Array.from(
            sidebar.querySelectorAll('a[href], button:not([disabled])')
        ).filter((element) => !element.hidden);
        if (!focusable.length) return;

        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    });
    document.addEventListener("keydown", function (event) {
        if (mobileSidebar.matches && event.key === "Escape" && toggle.getAttribute("aria-expanded") === "true") {
            setOpen(false);
        }
    });

    mobileSidebar.addEventListener("change", syncViewport);
    syncViewport();
})();
