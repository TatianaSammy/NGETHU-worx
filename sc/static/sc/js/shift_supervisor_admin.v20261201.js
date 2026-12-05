(function () {
  "use strict";

  function initialize(form) {
    var plant = form.querySelector('[name="treatment_plant"]');
    var section = form.querySelector('[name="section"]');
    var user = form.querySelector('[name="user"]');
    if (!plant || !section || !user) return;

    var endpoint = plant.dataset.supervisorOptionsUrl;
    if (!endpoint) return;

    var status = document.createElement("p");
    status.className = "help";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    var userRow = user.closest(".form-row");
    if (userRow) {
      userRow.appendChild(status);
    }

    function setOptions(select, items, placeholder, selectedValue, keepDisabled) {
      var valueToKeep = selectedValue === undefined ? select.value : String(selectedValue || "");
      select.replaceChildren(new Option(placeholder, ""));
      items.forEach(function (item) {
        var option = new Option(item.label, String(item.id));
        if (item.section_id) option.dataset.sectionId = String(item.section_id);
        if (item.section_label) option.dataset.sectionLabel = item.section_label;
        select.add(option);
      });
      select.value = items.some(function (item) { return String(item.id) === valueToKeep; }) ? valueToKeep : "";
      select.disabled = keepDisabled === true || items.length === 0;
      if (window.django && window.django.jQuery) {
        window.django.jQuery(select).trigger("change.select2");
      }
    }

    function selectProfileSection(userId, options) {
      var selected = options.find(function (item) { return String(item.id) === String(userId); });
      if (!selected) {
        section.value = "";
        return null;
      }
      var sectionOption = Array.from(section.options).find(function (item) {
        return item.value === String(selected.section_id);
      });
      section.value = sectionOption ? sectionOption.value : "";
      if (window.django && window.django.jQuery) {
        window.django.jQuery(section).trigger("change.select2");
      }
      return selected;
    }

    async function loadOptions(preserveUser) {
      var plantId = plant.value;
      var userId = preserveUser ? user.value : "";
      if (!plantId) {
        setOptions(section, [], "Set from user's profile", "", true);
        setOptions(user, [], "Select a treatment plant first", "");
        status.textContent = "Choose a treatment plant to load eligible section staff from Accounts profiles.";
        return;
      }

      status.textContent = "Loading section staff profiles…";
      var url = new URL(endpoint, window.location.origin);
      url.searchParams.set("plant_id", plantId);

      try {
        var response = await fetch(url, {
          credentials: "same-origin",
          headers: { "Accept": "application/json", "X-Requested-With": "XMLHttpRequest" }
        });
        var body = await response.text();
        var result;
        try {
          result = JSON.parse(body);
        } catch (_error) {
          var responseType = response.headers.get("content-type") || "unknown content type";
          throw new Error("Supervisor options returned " + responseType + " (HTTP " + response.status + "). Refresh the page or check the server response.");
        }
        if (!response.ok || !result.ok) {
          throw new Error(result.message || "Unable to load supervisor options (HTTP " + response.status + ").");
        }

        var sections = result.sections || [];
        var users = (result.users || []).map(function (item) {
          return Object.assign({}, item, {
            label: item.section_label ? item.label + " · " + item.section_label : item.label
          });
        });
        setOptions(section, sections, "Set automatically from selected user's profile", "", true);
        setOptions(user, users, "Select a section supervisor", userId);

        var selectedUser = user.value ? selectProfileSection(user.value, users) : null;
        if (selectedUser) {
          status.textContent = "Section is set from " + selectedUser.section_label + " in the selected user's Accounts profile.";
        } else if (!users.length) {
          status.textContent = "No eligible non-incharge active staff profiles were found in this plant.";
        } else {
          status.textContent = users.length + " eligible staff profile(s) available across section(s). Section will be assigned from their profile.";
        }
      } catch (error) {
        setOptions(section, [], "Set from user's profile", "", true);
        setOptions(user, [], "Unable to load staff", "");
        status.textContent = error.message;
      }
    }

    plant.addEventListener("change", function () { loadOptions(false); });
    user.addEventListener("change", function () {
      var selected = selectProfileSection(user.value, Array.from(user.options).filter(function (option) {
        return option.value;
      }).map(function (option) {
        return { id: option.value, section_id: option.dataset.sectionId, section_label: option.dataset.sectionLabel };
      }));
      if (selected && section.value) {
        status.textContent = "Section is set from " + selected.section_label + " in the selected user's Accounts profile.";
      } else {
        section.value = "";
        status.textContent = "Choose a user with an active section in their Accounts profile.";
      }
    });

    loadOptions(true);
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("form").forEach(initialize);
  });
})();
