(() => {
    "use strict";

    const shell = document.getElementById("app-shell");

    if (!shell) {
        return;
    }

    window.CA = window.CA || {};
    window.CA.state = window.CA.state || {};

    const isMobile = () =>
        window.matchMedia("(max-width: 1024px)").matches;
    const isWideDesktop = () =>
        window.matchMedia("(min-width: 1440px)").matches;

    const setDesktopState = (expanded) => {
        if (isMobile()) {
            return;
        }

        shell.classList.toggle("is-sidebar-expanded", expanded);
        shell.classList.toggle("is-sidebar-collapsed", !expanded);
        shell.classList.remove("is-sidebar-open");

        const state = expanded ? "expanded" : "collapsed";
        shell.dataset.sidebarState = state;
        window.CA.state.sidebarState = state;

        const sidebar = document.getElementById("ca-sidebar");
        if (sidebar) {
            sidebar.dataset.state = state;
        }

        const toggle = document.getElementById("sidebar-toggle");
        toggle?.setAttribute("aria-expanded", expanded ? "true" : "false");

        if (typeof window.CA.shell?.setSidebarState === "function") {
            window.CA.shell.setSidebarState(state);
        }
    };

    const setMobileState = (open) => {
        shell.classList.toggle("is-sidebar-open", open);
        shell.dataset.sidebarOpen = open ? "true" : "false";
        document.body.classList.toggle("ca-sidebar-open", open);

        const backdrop = document.getElementById("ca-sidebar-backdrop");
        if (backdrop) {
            backdrop.setAttribute("aria-hidden", open ? "false" : "true");
        }

        const toggle = document.getElementById("sidebar-toggle");
        toggle?.setAttribute("aria-expanded", open ? "true" : "false");
    };

    const closeMobileSidebar = () => setMobileState(false);
    const openMobileSidebar = () => setMobileState(true);

    const toggleSidebar = () => {
        if (isMobile()) {
            setMobileState(!shell.classList.contains("is-sidebar-open"));
            return;
        }

        const expanded = shell.classList.contains("is-sidebar-expanded");
        setDesktopState(!expanded);
    };

    const restoreSidebarState = () => {
        if (isMobile()) {
            shell.classList.remove("is-sidebar-hover");
            document.getElementById("ca-sidebar")?.classList.remove("is-hover-expanded");
            setMobileState(false);
            return;
        }

        setDesktopState(isWideDesktop());
        const sidebar = document.getElementById("ca-sidebar");
        shell.classList.remove("is-sidebar-hover");
        sidebar?.classList.remove("is-hover-expanded");
        if (sidebar && !isWideDesktop() && (
            sidebar.matches(":hover") ||
            sidebar.matches(":focus-visible") ||
            sidebar.querySelector(":focus-visible")
        )) {
            shell.classList.add("is-sidebar-hover");
            sidebar.classList.add("is-hover-expanded");
        }
    };

    const bindSidebar = () => {
        document.addEventListener("click", (event) => {
            const trigger = event.target.closest(
                "#sidebar-toggle, #sidebar-close, [data-action='toggle-sidebar'], [data-action='collapse-sidebar']"
            );

            if (trigger) {
                event.preventDefault();
                if (trigger.dataset.action === "collapse-sidebar" && !isMobile()) {
                    setDesktopState(false);
                    return;
                }
                toggleSidebar();
                return;
            }

            if (event.target.closest("#ca-sidebar-backdrop, .ca-sidebar-overlay")) {
                closeMobileSidebar();
                return;
            }

            if (isMobile() && event.target.closest("[data-sidebar-close]")) {
                closeMobileSidebar();
            }
        });

        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && isMobile()) {
                closeMobileSidebar();
            }
        });

        const sidebar = document.getElementById("ca-sidebar");
        if (sidebar) {
            let hoverTimer = null;

            sidebar.addEventListener("mouseenter", () => {
                if (isMobile()) return;
                if (!shell.classList.contains("is-sidebar-collapsed")) return;
                clearTimeout(hoverTimer);
                shell.classList.add("is-sidebar-hover");
                sidebar.classList.add("is-hover-expanded");
            });

            sidebar.addEventListener("mouseleave", () => {
                if (isMobile()) return;
                hoverTimer = setTimeout(() => {
                    if (sidebar.matches(":hover") || sidebar.matches(":focus-visible") || sidebar.querySelector(":focus-visible")) return;
                    shell.classList.remove("is-sidebar-hover");
                    sidebar.classList.remove("is-hover-expanded");
                }, 120);
            });

            sidebar.addEventListener("focusin", () => {
                if (isMobile() || !shell.classList.contains("is-sidebar-collapsed")) return;
                clearTimeout(hoverTimer);
                shell.classList.add("is-sidebar-hover");
                sidebar.classList.add("is-hover-expanded");
            });

            sidebar.addEventListener("focusout", () => {
                if (isMobile()) return;
                hoverTimer = setTimeout(() => {
                    if (sidebar.matches(":hover") || sidebar.matches(":focus-visible") || sidebar.querySelector(":focus-visible")) return;
                    shell.classList.remove("is-sidebar-hover");
                    sidebar.classList.remove("is-hover-expanded");
                }, 120);
            });
        }

        window.matchMedia("(max-width: 1024px)").addEventListener("change", restoreSidebarState);
        window.matchMedia("(min-width: 1440px)").addEventListener("change", restoreSidebarState);
    };

    const init = () => {
        restoreSidebarState();
        bindSidebar();

        window.CA.state.sidebarToggle = toggleSidebar;
        window.CA.state.openSidebar = openMobileSidebar;
        window.CA.state.closeSidebar = closeMobileSidebar;
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init, { once: true });
    } else {
        init();
    }
})();
