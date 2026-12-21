(function () {
  "use strict";

  function csrfToken() {
    var item = document.cookie.split(";").map(function (part) { return part.trim(); }).find(function (part) { return part.indexOf("csrftoken=") === 0; });
    var token = item ? decodeURIComponent(item.slice("csrftoken=".length)) : "";
    var meta = document.querySelector('meta[name="csrf-token"]');
    return token || (meta ? meta.content : "");
  }

  function scheduleActions() {
    var root = document.querySelector(".weekly-schedule-dashboard");
    if (!root) return;
    var dialog = document.getElementById("weekly-assignment-dialog");
    var form = document.getElementById("weekly-assignment-form");
    var toast = document.getElementById("weekly-action-toast");
    var users = [];
    var dragged = null;
    var toastTimer;

    function notify(message, isError) {
      if (!toast) return;
      toast.textContent = message;
      toast.dataset.state = isError ? "error" : "success";
      toast.classList.add("is-visible");
      window.clearTimeout(toastTimer);
      toastTimer = window.setTimeout(function () { toast.classList.remove("is-visible"); }, 4200);
    }

    function updateSelectionStatus() {
      var selected = document.querySelectorAll("#weekly-dialog-users .weekly-assignment-person input:checked").length;
      document.getElementById("weekly-dialog-selected-count").textContent = selected + " selected";
      if (selected) {
        document.getElementById("weekly-dialog-status").textContent = "Each selected person will be assigned using their selected SC rostered shift.";
      } else {
        document.getElementById("weekly-dialog-status").textContent = users.length
          ? "Select one or more staff members to assign this weekly task."
          : "No eligible rostered staff are available for this weekly window.";
      }
    }

    function renderUsers() {
      var container = document.getElementById("weekly-dialog-users");
      container.replaceChildren();
      users.forEach(function (person) {
        var row = document.createElement("label");
        row.className = "weekly-assignment-person";

        var checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.value = String(person.id);
        checkbox.setAttribute("aria-label", "Assign " + person.name);

        var name = document.createElement("span");
        name.className = "weekly-assignment-person-name";
        name.textContent = person.name;

        var shift = document.createElement("select");
        shift.className = "weekly-assignment-person-shift";
        shift.setAttribute("aria-label", "Rostered shift for " + person.name);
        (person.shifts || []).forEach(function (item) {
          shift.add(new Option(item.name, String(item.id)));
        });
        shift.value = String(person.default_shift_id || (person.shifts[0] && person.shifts[0].id) || "");
        shift.disabled = !person.shifts || person.shifts.length === 0;

        checkbox.addEventListener("change", function () {
          row.classList.toggle("is-selected", checkbox.checked);
          updateSelectionStatus();
        });
        row.append(checkbox, name, shift);
        container.appendChild(row);
      });
      if (!users.length) {
        var empty = document.createElement("p");
        empty.className = "weekly-assignment-empty";
        empty.textContent = "No active staff with a valid rostered shift were found for this week.";
        container.appendChild(empty);
      }
      updateSelectionStatus();
    }

    async function openAdd(record) {
      if (!dialog || !record) return;
      var taskId = record.dataset.taskId;
      if (!taskId) {
        notify("Task plan is not initialized for this cell.", true);
        return;
      }
      document.getElementById("weekly-dialog-status").textContent = "Checking available staff…";
      document.getElementById("weekly-dialog-task").value = taskId;
      document.getElementById("weekly-assignment-subtitle").textContent = (record.dataset.templateName || record.dataset.sectionName || "Routine task") + " · weekly ownership";
      document.getElementById("weekly-dialog-week-window").textContent = record.dataset.startDate + " to " + record.dataset.endDate;
      users = [];
      document.getElementById("weekly-dialog-users").replaceChildren();
      document.getElementById("weekly-dialog-selected-count").textContent = "0 selected";
      try {
        var url = new URL(root.dataset.optionsUrl, window.location.origin);
        url.searchParams.set("task_id", taskId);
        var response = await fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } });
        var result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.message || "Unable to load task candidates.");
        users = result.users || [];
        renderUsers();
        dialog.showModal();
      } catch (error) {
        document.getElementById("weekly-dialog-status").textContent = error.message;
        dialog.showModal();
      }
    }

    async function post(payload) {
      var response = await fetch(root.dataset.actionUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken(), "X-Requested-With": "XMLHttpRequest" },
        body: JSON.stringify(payload)
      });
      var result = await response.json();
      if (!response.ok || !result.ok) throw new Error(result.message || "The task schedule could not be updated.");
      return result;
    }

    root.addEventListener("click", function (event) {
      var trigger = event.target.closest("[data-open-weekly-add]");
      if (trigger) openAdd(trigger.closest("[data-weekly-dropzone]"));
    });
    root.addEventListener("contextmenu", function (event) {
      var record = event.target.closest("[data-weekly-dropzone]");
      if (!record || !dialog) return;
      event.preventDefault();
      openAdd(record);
    });
    root.addEventListener("dragstart", function (event) {
      var chip = event.target.closest("[data-assignment-id]");
      if (!chip || chip.getAttribute("draggable") !== "true") return;
      dragged = { id: chip.dataset.assignmentId, shiftId: chip.dataset.shiftId, plantId: chip.dataset.plantId, sectionId: chip.dataset.sectionId };
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", chip.dataset.assignmentId);
      chip.classList.add("is-dragging");
    });
    root.addEventListener("dragend", function (event) {
      var chip = event.target.closest("[data-assignment-id]");
      if (chip) chip.classList.remove("is-dragging");
      root.querySelectorAll(".is-drop-target").forEach(function (item) { item.classList.remove("is-drop-target"); });
      dragged = null;
    });
    root.addEventListener("dragover", function (event) {
      var record = event.target.closest("[data-weekly-dropzone]");
      if (!record || !dragged) return;
      event.preventDefault();
      record.classList.add("is-drop-target");
    });
    root.addEventListener("dragleave", function (event) {
      var record = event.target.closest("[data-weekly-dropzone]");
      if (record && !record.contains(event.relatedTarget)) record.classList.remove("is-drop-target");
    });
    root.addEventListener("drop", async function (event) {
      var record = event.target.closest("[data-weekly-dropzone]");
      if (!record || !dragged) return;
      event.preventDefault();
      record.classList.remove("is-drop-target");
      if (dragged.plantId !== record.dataset.plantId) {
        return notify("Weekly task assignments cannot be moved outside their treatment plant.", true);
      }
      var targetTask = Array.from(record.querySelectorAll("[data-task-target-id]"))
        .find(function (item) { return item.dataset.taskTargetSection === dragged.sectionId; });
      var taskId = targetTask ? targetTask.dataset.taskTargetId : "";
      if (!taskId) {
        return notify("This task cell has no plan for the staff member's section.", true);
      }
      try {
        await post({ action: "move", assignment_id: dragged.id, task_id: taskId, shift_id: dragged.shiftId || "" });
        notify("Weekly task assignment moved. Refreshing the schedule…", false);
        window.setTimeout(function () { window.location.reload(); }, 500);
      } catch (error) { notify(error.message, true); }
    });

    if (form) {
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        var selectedRows = Array.from(document.querySelectorAll("#weekly-dialog-users .weekly-assignment-person input:checked"));
        if (!selectedRows.length) {
          document.getElementById("weekly-dialog-status").textContent = "Select at least one staff member.";
          return;
        }
        var assignments = selectedRows.map(function (checkbox) {
          var row = checkbox.closest(".weekly-assignment-person");
          return { user_id: checkbox.value, shift_id: row.querySelector(".weekly-assignment-person-shift").value };
        });
        var submit = form.querySelector('[type="submit"]');
        submit.disabled = true;
        try {
          var result = await post({
            action: "add",
            task_id: document.getElementById("weekly-dialog-task").value,
            assignments: assignments
          });
          dialog.close();
          notify(result.message + " Refreshing the schedule…", false);
          window.setTimeout(function () { window.location.reload(); }, 500);
        } catch (error) { document.getElementById("weekly-dialog-status").textContent = error.message; }
        finally { submit.disabled = false; }
      });
      dialog.addEventListener("click", function (event) { if (event.target === dialog || event.target.closest("[data-close-weekly-dialog]")) dialog.close(); });
    }
  }

  function scheduleControls() {
    var root = document.querySelector(".weekly-schedule-dashboard");
    if (!root) return;
    var search = document.getElementById("weekly-schedule-search");
    var filter = document.getElementById("weekly-schedule-filter");
    var shiftFilter = document.getElementById("weekly-shift-filter");
    var density = document.getElementById("weekly-density-toggle");
    var reset = document.getElementById("weekly-filter-reset");
    var filtersForm = root.querySelector(".sc-assignment-filters");
    var filterToggle = document.getElementById("weekly-filter-toggle");
    var rosterHeader = root.querySelector(".sc-assignment-header");
    var plantFilter = filtersForm && filtersForm.querySelector('[name="plant"]');
    var sectionFilter = filtersForm && filtersForm.querySelector('[name="filter_section"]');
    if (filterToggle && rosterHeader) {
      function setHeaderVisibility(expanded) {
        rosterHeader.hidden = !expanded;
        filterToggle.setAttribute("aria-expanded", String(expanded));
        filterToggle.setAttribute("aria-label", expanded ? "Hide roster header" : "Show roster header");
        filterToggle.title = expanded ? "Hide roster header" : "Show roster header";
        var icon = filterToggle.querySelector("i");
        if (icon) icon.className = expanded ? "fas fa-minus" : "fas fa-plus";
      }
      try {
        setHeaderVisibility(window.sessionStorage.getItem("weekly-task-header-expanded") !== "false");
      } catch (error) {
        setHeaderVisibility(true);
      }
      filterToggle.addEventListener("click", function () {
        var expanded = filterToggle.getAttribute("aria-expanded") !== "true";
        setHeaderVisibility(expanded);
        try { window.sessionStorage.setItem("weekly-task-header-expanded", String(expanded)); } catch (error) { /* Browser storage is optional. */ }
      });
    }
    function submitFilters() {
      if (!filtersForm) return;
      if (typeof filtersForm.requestSubmit === "function") filtersForm.requestSubmit();
      else filtersForm.submit();
    }
    if (plantFilter && sectionFilter) {
      plantFilter.addEventListener("change", function () {
        sectionFilter.value = "";
        if (shiftFilter) shiftFilter.value = "";
        submitFilters();
      });
    }
    if (sectionFilter && shiftFilter && filtersForm.dataset.cascadeSection === "true") {
      sectionFilter.addEventListener("change", function () {
        shiftFilter.value = "";
        submitFilters();
      });
    }
    function apply() {
      var query = (search.value || "").trim().toLocaleLowerCase();
      var shiftId = shiftFilter ? shiftFilter.value : "";
      root.querySelectorAll("[data-weekly-row]").forEach(function (row) {
        var states = Array.from(row.querySelectorAll("[data-weekly-status]")).map(function (cell) { return cell.dataset.weeklyStatus; });
        var planned = states.filter(function (state) { return state !== "not-planned"; });
        var staffed = planned.length > 0 && planned.every(function (state) { return state === "staffed"; });
        var partial = states.indexOf("partial") >= 0 || (states.indexOf("staffed") >= 0 && states.indexOf("unassigned") >= 0);
        var open = !planned.length || states.indexOf("unassigned") >= 0;
        var statusValue = filter ? filter.value : "all";
        var matches = statusValue === "all" || (statusValue === "staffed" && staffed) || (statusValue === "partial" && partial) || (statusValue === "open" && open);
        row.hidden = !matches || (query && !row.textContent.toLocaleLowerCase().includes(query));
      });
      root.querySelectorAll(".weekly-task-cell").forEach(function (cell) {
        var assignees = Array.from(cell.querySelectorAll(".weekly-assignee"));
        var visibleCount = 0;
        assignees.forEach(function (assignee) {
          var assignmentShift = assignee.dataset.shiftId || "none";
          var visible = !shiftId || assignmentShift === shiftId;
          assignee.hidden = !visible;
          if (visible) visibleCount += 1;
        });
        var emptyMessage = cell.querySelector("[data-shift-filter-empty]");
        if (emptyMessage) emptyMessage.hidden = !shiftId || visibleCount > 0 || assignees.length === 0;
      });
    }
    if (search) search.addEventListener("input", apply);
    if (filter) filter.addEventListener("change", apply);
    if (shiftFilter) shiftFilter.addEventListener("change", apply);
    if (density) density.addEventListener("click", function () {
      var active = root.classList.toggle("is-compact");
      density.setAttribute("aria-pressed", String(active));
    });
    if (reset) reset.addEventListener("click", function () {
      var url = new URL(window.location.href);
      ["q", "shift", "task_status"].forEach(function (key) { url.searchParams.delete(key); });
      window.location.assign(url.toString());
    });
    apply();
  }

  document.addEventListener("DOMContentLoaded", function () { scheduleActions(); scheduleControls(); });
})();
