(() => {
    "use strict";

    if (window.QadPermissionPopup) {
        return;
    }

    const DEFAULT_DURATION_MS = 5000;
    const FADE_DURATION_MS = 400;

    function ensureStack() {
        let stack = document.getElementById("qad-permission-popup-stack");
        if (!stack) {
            stack = document.createElement("div");
            stack.id = "qad-permission-popup-stack";
            stack.className = "qad-perm-popup-stack";
            stack.setAttribute("aria-live", "assertive");
            stack.setAttribute("aria-atomic", "true");
            document.body.appendChild(stack);
        }
        return stack;
    }

    function escapeText(value) {
        const div = document.createElement("div");
        div.textContent = value == null ? "" : String(value);
        return div.innerHTML;
    }

    function dismissPopup(node) {
        if (!node || node.dataset.dismissed === "1") {
            return;
        }
        node.dataset.dismissed = "1";
        if (node._countdownTimer) {
            window.clearInterval(node._countdownTimer);
        }
        if (node._dismissTimeout) {
            window.clearTimeout(node._dismissTimeout);
        }
        node.classList.remove("is-visible");
        node.classList.add("is-fading");
        window.setTimeout(() => {
            if (node.parentNode) {
                node.parentNode.removeChild(node);
            }
        }, FADE_DURATION_MS);
    }

    function show(message, options = {}) {
        const text = String(message || "").trim();
        if (!text) {
            return null;
        }
        if (!document.body) {
            document.addEventListener("DOMContentLoaded", () => show(text, options), { once: true });
            return null;
        }

        const durationMs = Math.max(1000, Number(options.durationMs) || DEFAULT_DURATION_MS);
        const title = String(options.title || "Authorization Required").trim();
        const stack = options.container || ensureStack();

        const existing = stack.querySelectorAll(".qad-perm-popup");
        for (const item of existing) {
            if (item.dataset.messageText === text && item.dataset.dismissed !== "1") {
                return item;
            }
        }

        const totalSeconds = Math.ceil(durationMs / 1000);
        const popup = document.createElement("div");
        popup.className = "qad-perm-popup";
        popup.setAttribute("role", "alertdialog");
        popup.setAttribute("aria-label", title);
        popup.dataset.messageText = text;
        popup.dataset.durationMs = String(durationMs);

        popup.innerHTML = `
            <div class="qad-perm-popup__accent"></div>
            <div class="qad-perm-popup__inner">
                <div class="qad-perm-popup__icon" aria-hidden="true">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                        <rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect>
                        <path d="M7 11V7a5 5 0 0 1 10 0v4"></path>
                    </svg>
                </div>
                <div class="qad-perm-popup__body">
                    <div class="qad-perm-popup__header">
                        <h4 class="qad-perm-popup__title">${escapeText(title)}</h4>
                        <span class="qad-perm-popup__timer">${totalSeconds}s</span>
                    </div>
                    <p class="qad-perm-popup__message">${escapeText(text)}</p>
                </div>
                <button type="button" class="qad-perm-popup__close" aria-label="Dismiss notification">&times;</button>
            </div>
            <div class="qad-perm-popup__track">
                <div class="qad-perm-popup__progress"></div>
            </div>
        `;

        stack.appendChild(popup);

        const closeBtn = popup.querySelector(".qad-perm-popup__close");
        const timerBadge = popup.querySelector(".qad-perm-popup__timer");
        const progress = popup.querySelector(".qad-perm-popup__progress");

        if (closeBtn) {
            closeBtn.addEventListener("click", () => dismissPopup(popup));
        }

        window.requestAnimationFrame(() => {
            popup.classList.add("is-visible");
            if (progress) {
                progress.style.transition = `width ${durationMs}ms linear`;
                window.requestAnimationFrame(() => {
                    progress.style.width = "0%";
                });
            }
        });

        const startedAt = Date.now();
        popup._countdownTimer = window.setInterval(() => {
            const remaining = Math.max(0, Math.ceil((durationMs - (Date.now() - startedAt)) / 1000));
            if (timerBadge) {
                timerBadge.textContent = `${remaining}s`;
            }
            if (remaining <= 0) {
                window.clearInterval(popup._countdownTimer);
            }
        }, 1000);

        popup._dismissTimeout = window.setTimeout(() => {
            dismissPopup(popup);
        }, durationMs);

        return popup;
    }

    function hydrateQueuedPopups() {
        const dataEl = document.getElementById("qad-permission-popups-data");
        if (!dataEl) {
            return;
        }
        try {
            const payload = JSON.parse(dataEl.textContent || "[]");
            if (Array.isArray(payload)) {
                payload.forEach((item) => {
                    if (item && item.message) {
                        show(item.message, {
                            title: item.title,
                            durationMs: item.duration_ms || DEFAULT_DURATION_MS,
                        });
                    }
                });
            }
        } catch (_err) {
            // Ignore malformed popup queue payloads cleanly.
        }
    }

    if (typeof window.fetch === "function" && !window.__qadPermFetchWrapped) {
        const originalFetch = window.fetch.bind(window);
        window.__qadPermFetchWrapped = true;
        window.fetch = async (...args) => {
            const response = await originalFetch(...args);
            if (response && response.status === 403) {
                const contentType = (response.headers.get("content-type") || "").toLowerCase();
                if (contentType.includes("application/json")) {
                    response.clone().json().then((payload) => {
                        const msg = payload && (payload.message || payload.error || payload.detail);
                        if (msg) {
                            show(msg, {
                                title: (payload && payload.title) || "Authorization Required",
                                durationMs: (payload && payload.duration_ms) || DEFAULT_DURATION_MS,
                            });
                        }
                    }).catch(() => {});
                }
            }
            return response;
        };
    }

    window.QadPermissionPopup = {
        DURATION_MS: DEFAULT_DURATION_MS,
        show,
        dismiss: dismissPopup,
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", hydrateQueuedPopups, { once: true });
    } else {
        hydrateQueuedPopups();
    }
})();
