document.addEventListener("DOMContentLoaded", () => {

    const sidebars = Array.from(document.querySelectorAll(".sidebar"));
    const sidebarToggles = Array.from(document.querySelectorAll("#sidebarToggle, [data-sidebar-toggle]"));
    const mobileSidebar = window.matchMedia("(max-width: 768px)");
    const expandedSidebar = window.matchMedia("(min-width: 1440px)");

    /* Theme is owned by the shared multi-palette ThemeEngine. */
    const cycleTheme = () => {
        if (window.ThemeEngine && typeof window.ThemeEngine.cycle === "function") {
            window.ThemeEngine.cycle();
        }
    };

    const setCollapsed = (state) => {
        document.body.classList.toggle("sidebar-collapsed", state);
        sidebars.forEach((sidebar) => sidebar.classList.toggle("collapsed", state));
    };

    const initSidebar = () => {
        if (!sidebars.length) return;

        let collapseTimer = null;
        const syncToggles = (expanded) => {
            sidebarToggles.forEach((toggle) => {
                toggle.setAttribute("aria-expanded", String(expanded));
                toggle.setAttribute("aria-label", expanded ? "Close navigation" : "Open navigation");
                toggle.setAttribute("title", expanded ? "Close navigation" : "Open navigation");
            });
        };
        const setMobileOpen = (open) => {
            document.body.classList.toggle("sidebar-open", open);
            setCollapsed(!open);
            syncToggles(open);
        };
        const resetForViewport = () => {
            window.clearTimeout(collapseTimer);
            document.body.classList.remove("sidebar-open");
            const hoveredOrFocused = !mobileSidebar.matches && sidebars.some((sidebar) =>
                sidebar.matches(":hover") ||
                sidebar.matches(":focus-visible") ||
                Boolean(sidebar.querySelector(":focus-visible"))
            );
            const collapsed = !expandedSidebar.matches && !hoveredOrFocused;
            setCollapsed(collapsed);
            syncToggles(!collapsed);
        };
        const expandOnIntent = () => {
            if (mobileSidebar.matches) return;
            window.clearTimeout(collapseTimer);
            setCollapsed(false);
            syncToggles(true);
        };
        const collapseAfterIntent = () => {
            if (mobileSidebar.matches) return;
            window.clearTimeout(collapseTimer);
            collapseTimer = window.setTimeout(() => {
                const stillInUse = sidebars.some((sidebar) =>
                    sidebar.matches(":hover") ||
                    sidebar.matches(":focus-visible") ||
                    Boolean(sidebar.querySelector(":focus-visible"))
                );
                if (stillInUse) return;
                const collapsed = !expandedSidebar.matches;
                setCollapsed(collapsed);
                syncToggles(!collapsed);
            }, 100);
        };

        resetForViewport();
        sidebars.forEach((sidebar) => {
            sidebar.addEventListener("mouseenter", expandOnIntent);
            sidebar.addEventListener("mouseleave", collapseAfterIntent);
            sidebar.addEventListener("focusin", expandOnIntent);
            sidebar.addEventListener("focusout", collapseAfterIntent);
        });

        sidebarToggles.forEach((toggle) => {
            toggle.addEventListener("click", (event) => {
                event.preventDefault();
                if (mobileSidebar.matches) {
                    setMobileOpen(!document.body.classList.contains("sidebar-open"));
                    return;
                }
                const expanded = document.body.classList.contains("sidebar-collapsed");
                setCollapsed(!expanded);
                syncToggles(expanded);
            });
        });

        document.addEventListener("click", (event) => {
            if (!mobileSidebar.matches || !document.body.classList.contains("sidebar-open")) return;
            if (event.target.closest(".sidebar, #sidebarToggle, [data-sidebar-toggle]")) return;
            setMobileOpen(false);
        });
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && mobileSidebar.matches && document.body.classList.contains("sidebar-open")) {
                setMobileOpen(false);
            }
        });

        mobileSidebar.addEventListener("change", resetForViewport);
        expandedSidebar.addEventListener("change", resetForViewport);
        sidebarToggles.forEach((toggle) => {
            toggle.hidden = !sidebars.length;
        });
    };

    const initSubmenus = () => {
        document.querySelectorAll(".toggle-children").forEach(toggle => {
            toggle.addEventListener("click", e => {
                e.preventDefault();
                const parent = toggle.closest(".sidebar-item");
                if (parent) parent.classList.toggle("open");
            });
        });
    };

    const initTabs = () => {
        document.querySelectorAll('[data-bs-toggle="tab"]').forEach(tabEl => {
            tabEl.addEventListener("shown.bs.tab", event => {
                console.log("Active tab:", event.target.textContent.trim());
            });
        });
    };

    const initGlobalKeyboardShortcuts = () => {
        document.addEventListener("keydown", (e) => {
            if (e.ctrlKey && e.key.toLowerCase() === "j") {
                cycleTheme();
            }
        });
    };

    const init = () => {
        initSidebar();
        initSubmenus();
        initTabs();
        initGlobalKeyboardShortcuts();
    };

    init();
});
