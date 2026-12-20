(function () {
  "use strict";

  function csrfToken() {
    var item = document.cookie.split(";").map(function (part) { return part.trim(); }).find(function (part) { return part.indexOf("csrftoken=") === 0; });
    var token = item ? decodeURIComponent(item.slice("csrftoken=".length)) : "";
    var meta = document.querySelector('meta[name="csrf-token"]');
    return token || (meta ? meta.content : "");
  }

  function localDate(year, month, day) {
    return new Date(year, month - 1, day);
  }

  function isoDate(date) {
    return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")].join("-");
  }

  function readableDate(date, options) {
    return new Intl.DateTimeFormat(undefined, options).format(date);
  }

  async function readJsonResponse(response) {
    var text = await response.text();
    var result;
    try {
      result = JSON.parse(text);
    } catch (_error) {
      throw new Error("The server returned an invalid response (HTTP " + response.status + "). Please retry; if it continues, contact your administrator.");
    }
    if (!response.ok || !result.ok) {
      throw new Error(result.message || "The server could not complete this public holiday request (HTTP " + response.status + ").");
    }
    return result;
  }

  function publicHolidayCalendar() {
    var root = document.querySelector(".sc-assignment-dashboard");
    var openButton = document.getElementById("sc-public-holiday-open");
    var dialog = document.getElementById("sc-public-holiday-dialog");
    if (!root || !openButton || !dialog) return;

    var monthLabel = document.getElementById("sc-public-holiday-month");
    var grid = document.getElementById("sc-public-holiday-grid");
    var holidayCount = document.getElementById("sc-public-holiday-count");
    var status = document.getElementById("sc-public-holiday-status");
    var nameInput = document.getElementById("sc-public-holiday-name");
    var notesInput = document.getElementById("sc-public-holiday-notes");
    var today = new Date();
    var params = new URLSearchParams(window.location.search);
    var displayed = new Date(
      Number(params.get("year")) || today.getFullYear(),
      (Number(params.get("month")) || today.getMonth() + 1) - 1,
      1
    );
    var holidays = new Map();
    var busy = false;
    var hasChanged = false;
    var reloadAfterClose = false;
    var loadSequence = 0;

    function setStatus(message, state) {
      status.textContent = message || "";
      status.dataset.state = state || "";
    }

    function setMonth(delta) {
      displayed = new Date(displayed.getFullYear(), displayed.getMonth() + delta, 1);
      loadMonth();
    }

    async function loadMonth() {
      var sequence = ++loadSequence;
      monthLabel.textContent = readableDate(displayed, { month: "long", year: "numeric" });
      grid.replaceChildren();
      holidayCount.textContent = "Loading this month’s holidays…";
      setStatus("Loading declared holidays…");
      var url = new URL(root.dataset.holidayCalendarUrl, window.location.origin);
      url.searchParams.set("year", String(displayed.getFullYear()));
      url.searchParams.set("month", String(displayed.getMonth() + 1));
      try {
        var response = await fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } });
        var result = await readJsonResponse(response);
        if (sequence !== loadSequence) return;
        holidays = new Map((result.holidays || []).map(function (item) { return [item.date, item]; }));
        renderCalendar();
        renderCount();
        setStatus("Click a date to declare it. Select an orange date to remove it.");
      } catch (error) {
        if (sequence !== loadSequence) return;
        grid.replaceChildren();
        setStatus(error.message, "error");
      }
    }

    function renderCalendar() {
      var year = displayed.getFullYear();
      var month = displayed.getMonth() + 1;
      var firstDay = localDate(year, month, 1);
      var leadingBlanks = (firstDay.getDay() + 6) % 7;
      var daysInMonth = new Date(year, month, 0).getDate();
      var totalSlots = Math.ceil((leadingBlanks + daysInMonth) / 7) * 7;
      grid.style.setProperty("--weeks", String(totalSlots / 7));
      var fragment = document.createDocumentFragment();
      for (var i = 0; i < totalSlots; i += 1) {
        var dayNumber = i - leadingBlanks + 1;
        if (dayNumber < 1 || dayNumber > daysInMonth) {
          var empty = document.createElement("span");
          empty.className = "sc-public-holiday-empty";
          empty.setAttribute("aria-hidden", "true");
          fragment.appendChild(empty);
          continue;
        }
        var date = localDate(year, month, dayNumber);
        var dateKey = isoDate(date);
        var holiday = holidays.get(dateKey);
        var button = document.createElement("button");
        button.type = "button";
        button.className = "sc-public-holiday-day";
        button.dataset.date = dateKey;
        button.setAttribute("aria-pressed", String(Boolean(holiday)));
        button.setAttribute("aria-label", readableDate(date, { weekday: "long", day: "numeric", month: "long", year: "numeric" }) + (holiday ? ", public holiday: " + holiday.name + ". Click to remove." : ". Click to declare a public holiday."));
        button.title = holiday ? holiday.name + " · click to remove" : "Click to declare a public holiday";
        var dayNumberLabel = document.createElement("span");
        dayNumberLabel.textContent = String(dayNumber);
        button.appendChild(dayNumberLabel);
        if (holiday) button.classList.add("is-holiday");
        if (isoDate(date) === isoDate(today)) button.classList.add("is-today");
        button.disabled = busy;
        fragment.appendChild(button);
      }
      grid.replaceChildren(fragment);
    }

    function renderCount() {
      var items = Array.from(holidays.values()).sort(function (left, right) { return left.date.localeCompare(right.date); });
      var count = items.length;
      holidayCount.textContent = count + (count === 1 ? " holiday date this month" : " holiday dates this month");
    }

    async function updateHoliday(date, action) {
      if (busy) return;
      var holiday = holidays.get(date);
      if (action === "remove") {
        var dateForPrompt = new Date(date + "T12:00:00");
        if (!window.confirm("Remove " + (holiday ? holiday.name : "the public holiday mark") + " for " + readableDate(dateForPrompt, { weekday: "long", day: "numeric", month: "long", year: "numeric" }) + "?")) return;
      }
      busy = true;
      renderCalendar();
      setStatus(action === "declare" ? "Saving public holiday…" : "Removing public holiday…");
      try {
        var response = await fetch(root.dataset.holidayActionUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken(), "X-Requested-With": "XMLHttpRequest" },
          body: JSON.stringify({
            action: action,
            date: date,
            name: nameInput.value.trim() || "Public holiday",
            notes: notesInput.value.trim()
          })
        });
        var result = await readJsonResponse(response);
        hasChanged = true;
        await loadMonth();
        setStatus(result.message, "success");
      } catch (error) {
        setStatus(error.message, "error");
      } finally {
        busy = false;
        renderCalendar();
        if (reloadAfterClose && hasChanged) window.location.reload();
      }
    }

    grid.addEventListener("click", function (event) {
      var button = event.target.closest("[data-date]");
      if (!button || busy) return;
      var date = button.dataset.date;
      updateHoliday(date, holidays.has(date) ? "remove" : "declare");
    });
    document.getElementById("sc-public-holiday-previous").addEventListener("click", function () { setMonth(-1); });
    document.getElementById("sc-public-holiday-next").addEventListener("click", function () { setMonth(1); });
    document.getElementById("sc-public-holiday-today").addEventListener("click", function () {
      displayed = new Date(today.getFullYear(), today.getMonth(), 1);
      loadMonth();
    });
    openButton.addEventListener("click", function () {
      if (!dialog.open) dialog.showModal();
      loadMonth();
    });
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog || event.target.closest("[data-close-public-holidays]")) dialog.close();
    });
    dialog.addEventListener("close", function () {
      if (hasChanged) window.location.reload();
      else if (busy) reloadAfterClose = true;
    });
  }

  document.addEventListener("DOMContentLoaded", publicHolidayCalendar);
})();
