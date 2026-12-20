document.addEventListener("DOMContentLoaded", () => {
    const submenuToggles = document.querySelectorAll(".toggle-children");

    // =========================
    // Submenu toggling
    // =========================
    submenuToggles.forEach(toggle => {
        toggle.addEventListener("click", e => {
            e.preventDefault();
            const parent = toggle.parentElement;
            if (!parent) return;
            const submenu = parent.querySelector(".sidebar-submenu");

            parent.classList.toggle("open");

            if (submenu) {
                if (parent.classList.contains("open")) {
                    submenu.style.maxHeight = submenu.scrollHeight + "px";
                } else {
                    submenu.style.maxHeight = "0px";
                }
            }
        });
    });

    // =========================
    // Open submenus on page load
    // =========================
    document.querySelectorAll(".sidebar-item.open .sidebar-submenu").forEach(submenu => {
        submenu.style.maxHeight = submenu.scrollHeight + "px";
    });
});

