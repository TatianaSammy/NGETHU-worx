(function () {
  "use strict";

  function val(form, name, fallback) {
    var el = form ? form.querySelector('[name="' + name + '"]') : null;
    return el ? String(el.value || "") : String(fallback || "");
  }

  function populateBrowserVoices(form) {
    var input = form.querySelector('[name="browser_voice_name"]');
    if (!input || !window.speechSynthesis) return;
    var listId = "qad-browser-voices-list";
    var datalist = document.getElementById(listId);
    if (!datalist) {
      datalist = document.createElement("datalist");
      datalist.id = listId;
      document.body.appendChild(datalist);
    }
    input.setAttribute("list", listId);

    function refresh() {
      var voices = window.speechSynthesis.getVoices ? window.speechSynthesis.getVoices() : [];
      if (!voices.length) return;
      datalist.replaceChildren();
      voices.forEach(function (v) {
        var opt = document.createElement("option");
        opt.value = v.name;
        opt.label = v.name + " (" + v.lang + (v.localService ? ", offline" : "") + ")";
        datalist.appendChild(opt);
      });
    }

    refresh();
    if (typeof window.speechSynthesis.addEventListener === "function") {
      window.speechSynthesis.addEventListener("voiceschanged", refresh);
    }
  }

  function initPanel(panel) {
    var form = panel.closest("form");
    if (!form) return;
    populateBrowserVoices(form);

    var previewUrl = panel.dataset.previewUrl || "/alerts/voice-settings/preview/";
    var sampleInput = panel.querySelector("[data-voice-sample-text]");
    var serverBtn = panel.querySelector("[data-voice-test-server]");
    var browserBtn = panel.querySelector("[data-voice-test-browser]");
    var audioEl = panel.querySelector("[data-voice-preview-audio]");
    var statusEl = panel.querySelector("[data-voice-preview-status]");
    var activeObjectUrl = "";

    function setStatus(msg, isError) {
      if (!statusEl) return;
      statusEl.textContent = msg;
      statusEl.style.color = isError ? "#dc2626" : "#0369a1";
    }

    if (serverBtn) {
      serverBtn.addEventListener("click", async function () {
        var url = new URL(previewUrl, window.location.origin);
        [
          "engine_mode",
          "language",
          "gtts_tld",
          "voice_gender",
          "voice_variant",
          "speaking_rate_wpm",
          "pitch",
          "word_gap_ms",
          "volume",
          "speech_prefix",
          "browser_voice_name",
        ].forEach(function (field) {
          url.searchParams.set(field, val(form, field, ""));
        });
        if (sampleInput && sampleInput.value.trim()) {
          url.searchParams.set("text", sampleInput.value.trim());
        }

        serverBtn.disabled = true;
        setStatus("Synthesizing preview audio…", false);
        try {
          var res = await fetch(url.toString(), {
            credentials: "same-origin",
            cache: "no-store",
          });
          if (res.status === 204) {
            setStatus("Browser Speech Only mode has no server audio; click Test Browser Speech.", false);
            return;
          }
          if (!res.ok) {
            throw new Error("Preview returned HTTP " + res.status);
          }
          var blob = await res.blob();
          if (activeObjectUrl) URL.revokeObjectURL(activeObjectUrl);
          activeObjectUrl = URL.createObjectURL(blob);
          if (audioEl) {
            var volumeVal = parseFloat(val(form, "volume", "1.0"));
            audioEl.src = activeObjectUrl;
            audioEl.volume = isNaN(volumeVal) ? 1.0 : Math.max(0, Math.min(1, volumeVal));
            audioEl.hidden = false;
            await audioEl.play();
          }
          setStatus("Playing server voice preview (" + (blob.type || "audio") + ").", false);
        } catch (err) {
          setStatus("Could not play server voice preview: " + err.message, true);
        } finally {
          serverBtn.disabled = false;
        }
      });
    }

    if (browserBtn) {
      browserBtn.addEventListener("click", function () {
        if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
          setStatus("Browser speech synthesis is not supported in this browser.", true);
          return;
        }
        var prefix = val(form, "speech_prefix", "").trim();
        var body = (sampleInput && sampleInput.value.trim()) || "This is a sample notification from Nairobi Water Quality Assurance Lab.";
        var fullText = prefix ? prefix + " " + body : body;
        var wpm = parseFloat(val(form, "speaking_rate_wpm", "160")) || 160;
        var pitchVal = parseFloat(val(form, "pitch", "50"));
        var volVal = parseFloat(val(form, "volume", "1.0"));
        var langVal = val(form, "language", "en-gb");
        var genderVal = val(form, "voice_gender", "auto");
        var exactName = val(form, "browser_voice_name", "").trim();

        var voices = window.speechSynthesis.getVoices ? window.speechSynthesis.getVoices() : [];
        var chosen = null;
        if (exactName) {
          chosen = voices.find(function (v) { return v.name === exactName; }) || null;
        }
        if (!chosen && genderVal !== "auto") {
          var hints = genderVal === "female"
            ? /female|zira|hazel|susan|aria|jenny|sonia|libby|samantha|victoria|karen|serena|fiona|moira|tessa/i
            : /male|david|mark|george|ryan|guy|daniel|arthur|alex|oliver|thomas/i;
          var langPrefix = langVal.split("-")[0].toLowerCase();
          chosen = voices.find(function (v) {
            return (v.lang || "").toLowerCase().startsWith(langPrefix) && hints.test(v.name || "");
          }) || voices.find(function (v) { return hints.test(v.name || ""); }) || null;
        }
        if (!chosen) {
          var base = langVal.split("-")[0].toLowerCase();
          chosen = voices.find(function (v) { return (v.lang || "").toLowerCase() === langVal.toLowerCase(); })
            || voices.find(function (v) { return (v.lang || "").toLowerCase().startsWith(base); })
            || voices[0]
            || null;
        }

        try { window.speechSynthesis.cancel(); } catch (_) {}
        var utt = new SpeechSynthesisUtterance(fullText);
        if (chosen) {
          utt.voice = chosen;
          utt.lang = chosen.lang || langVal;
        } else {
          utt.lang = langVal || "en-GB";
        }
        utt.rate = Math.max(0.5, Math.min(2.0, wpm / 160.0));
        utt.pitch = isNaN(pitchVal) ? 1.0 : Math.max(0.1, Math.min(2.0, pitchVal / 50.0));
        utt.volume = isNaN(volVal) ? 1.0 : Math.max(0.0, Math.min(1.0, volVal));
        utt.onend = function () { setStatus("Browser speech preview finished.", false); };
        utt.onerror = function () { setStatus("Browser speech failed.", true); };
        setStatus("Speaking with browser voice" + (chosen ? " (" + chosen.name + ")" : "") + "…", false);
        window.speechSynthesis.speak(utt);
      });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-voice-preview-panel]").forEach(initPanel);
  });
})();
