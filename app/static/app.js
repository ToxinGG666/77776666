(() => {
  const STORAGE_KEY = "weatherpulse_openweather_api_key";

  const keyInput = document.getElementById("api-key-input");
  const rememberCheckbox = document.getElementById("remember-key-checkbox");
  const saveKeyBtn = document.getElementById("save-key-btn");
  const clearKeyBtn = document.getElementById("clear-key-btn");
  const toggleKeyBtn = document.getElementById("toggle-key-btn");
  const keyStatus = document.getElementById("key-status");
  const cityInput = document.getElementById("city-input");
  const weatherForm = document.getElementById("weather-form");

  function getStoredKey() {
    const fromSession = sessionStorage.getItem(STORAGE_KEY);
    if (fromSession) return { key: fromSession, persistent: false };
    const fromLocal = localStorage.getItem(STORAGE_KEY);
    if (fromLocal) return { key: fromLocal, persistent: true };
    return { key: "", persistent: false };
  }

  function updateStatusBadge(hasKey, persistent) {
    if (!keyStatus) return;
    if (hasKey) {
      keyStatus.textContent = persistent ? "已套用（記住於此裝置）" : "已套用（僅本次分頁）";
      keyStatus.className = "status-pill status-ready";
    } else {
      keyStatus.textContent = "未設定 Key";
      keyStatus.className = "status-pill status-empty";
    }
  }

  function syncKeyFromStorage() {
    if (!keyInput) return;
    const { key, persistent } = getStoredKey();
    keyInput.value = key;
    if (rememberCheckbox) rememberCheckbox.checked = persistent;
    updateStatusBadge(Boolean(key), persistent);
  }

  function saveKey() {
    if (!keyInput) return;
    const value = keyInput.value.trim();
    sessionStorage.removeItem(STORAGE_KEY);
    localStorage.removeItem(STORAGE_KEY);

    if (!value) {
      updateStatusBadge(false, false);
      return;
    }

    const persistent = Boolean(rememberCheckbox && rememberCheckbox.checked);
    if (persistent) {
      localStorage.setItem(STORAGE_KEY, value);
    } else {
      sessionStorage.setItem(STORAGE_KEY, value);
    }
    updateStatusBadge(true, persistent);
  }

  function clearKey() {
    sessionStorage.removeItem(STORAGE_KEY);
    localStorage.removeItem(STORAGE_KEY);
    if (keyInput) keyInput.value = "";
    if (rememberCheckbox) rememberCheckbox.checked = false;
    updateStatusBadge(false, false);
  }

  syncKeyFromStorage();

  if (saveKeyBtn) saveKeyBtn.addEventListener("click", saveKey);
  if (clearKeyBtn) clearKeyBtn.addEventListener("click", clearKey);
  if (rememberCheckbox) {
    rememberCheckbox.addEventListener("change", () => {
      if (keyInput && keyInput.value.trim()) saveKey();
    });
  }
  if (toggleKeyBtn && keyInput) {
    toggleKeyBtn.addEventListener("click", () => {
      const showing = keyInput.type === "text";
      keyInput.type = showing ? "password" : "text";
      toggleKeyBtn.textContent = showing ? "顯示" : "隱藏";
    });
  }

  // Always attach the user's BYOK key via HTTP Header on HTMX requests
  document.body.addEventListener("htmx:configRequest", (event) => {
    const activeKey = (keyInput && keyInput.value.trim()) || getStoredKey().key;
    if (activeKey) {
      event.detail.headers["X-API-Key"] = activeKey;
    }
  });

  // Quick-pick and cached city chips
  document.addEventListener("click", async (event) => {
    const chip = event.target.closest(".chip[data-city]");
    if (chip && cityInput && weatherForm) {
      cityInput.value = chip.dataset.city || "";
      if (typeof htmx !== "undefined") {
        htmx.trigger(weatherForm, "submit");
      } else {
        weatherForm.requestSubmit();
      }
      return;
    }

    const snapBtn = event.target.closest("#create-snapshot-btn");
    if (snapBtn) {
      const shareResult = document.getElementById("snapshot-share-result");
      const rawData = snapBtn.dataset.snapshot;
      if (!rawData || !shareResult) return;

      snapBtn.disabled = true;
      snapBtn.textContent = "建立中...";
      shareResult.hidden = false;
      shareResult.textContent = "";

      try {
        const resp = await fetch("/api/snapshots", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: rawData,
        });
        const data = await resp.json();
        if (!resp.ok) {
          shareResult.textContent = data.error || "建立分享連結失敗。";
          return;
        }

        const link = document.createElement("a");
        link.href = data.path;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = data.url;

        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "btn btn-ghost";
        copyBtn.textContent = "複製連結";
        copyBtn.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(data.url);
            copyBtn.textContent = "已複製！";
            setTimeout(() => {
              copyBtn.textContent = "複製連結";
            }, 1500);
          } catch {
            copyBtn.textContent = "請手動複製";
          }
        });

        const note = document.createElement("span");
        note.className = "helper-muted";
        note.textContent = `（保存至 ${data.expires_at}）`;

        shareResult.appendChild(link);
        shareResult.appendChild(copyBtn);
        shareResult.appendChild(note);
      } catch {
        shareResult.textContent = "網路連線失敗，請稍後再試。";
      } finally {
        snapBtn.disabled = false;
        snapBtn.textContent = "產生公開分享連結";
      }
    }
  });
})();
