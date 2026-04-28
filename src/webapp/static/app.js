const app = {
  snapshot: null,
  selectedTaskIds: new Set(),
  modalMode: "",
  modalData: null,
  currentAudio: null,
  pollingTimer: null,
  lastBusyState: false,
  overviewReloadPending: false,
  localOverviewProgress: null,
  overviewStandalone: false,
  overviewZoom: 1,
  overviewScaleDurationMs: 0,
  overviewSelectionMode: "noise",
  smartTrimPreviewRunning: false,
  selectedTrimSampleIds: new Set(),
  trimSampleManagerBusy: false,
};

const CLIENT_SETTINGS_KEY = "audio-webapp-ui-settings";
const SMART_TRIM_PREVIEW_LABEL = "预览智能裁剪范围";

const dom = {};

document.addEventListener("DOMContentLoaded", () => {
  cacheDom();
  ensureTrimDetectModeControl();
  loadClientSettings();
  setOverviewZoom(app.overviewZoom);
  app.overviewStandalone = new URLSearchParams(window.location.search).has("overview");
  bindEvents();
  refreshState(true);
  app.pollingTimer = window.setInterval(() => refreshState(false), 1200);
  if (app.overviewStandalone) {
    activateStandaloneOverview();
  }
});

function cacheDom() {
  const ids = [
    "page-shell",
    "import-files-btn",
    "import-folder-btn",
    "open-output-btn",
    "remove-selected-btn",
    "clear-all-btn",
    "exit-app-btn",
    "output-dir-input",
    "select-output-btn",
    "trim-lead-input",
    "trim-tail-input",
    "trim-detect-mode-select",
    "trim-model-precision-select",
    "trim-sample-guided-toggle",
    "trim-sample-guided-status",
    "manage-trim-samples-btn",
    "save-margins-btn",
    "convert-btn",
    "retry-btn",
    "export-btn",
    "excel-source-input",
    "excel-source-btn",
    "excel-qa-template-select",
    "excel-process-btn",
    "excel-result-summary",
    "excel-ending-warnings",
    "excel-result-files",
    "excel-qa-output",
    "excel-import-output",
    "task-summary",
    "select-all-checkbox",
    "task-table-body",
    "total-count",
    "converted-count",
    "trimmed-count",
    "failed-count",
    "open-source-overview-btn",
    "open-converted-overview-btn",
    "overview-hint",
    "status-text",
    "progress-fill",
    "progress-label",
    "log-list",
    "overview-modal",
    "modal-eyebrow",
    "modal-title",
    "modal-note",
    "close-modal-btn",
    "modal-count-badge",
    "modal-scale-badge",
    "modal-noise-badge",
    "wave-zoom-input",
    "wave-zoom-label",
    "modal-padding-panel",
    "silence-lead-input",
    "silence-tail-input",
    "silence-insert-input",
    "modal-gain-panel",
    "gain-mode-select",
    "gain-db-field",
    "gain-db-input",
    "gain-preset-field",
    "gain-preset-select",
    "gain-intensity-field",
    "gain-intensity-select",
    "gain-preserve-field",
    "gain-preserve-toggle",
    "modal-batch-gain-btn",
    "modal-batch-smart-noise-btn",
    "modal-batch-noise-btn",
    "modal-preview-smart-trim-btn",
    "modal-batch-trim-btn",
    "modal-selection-mode-panel",
    "modal-selection-mode-label",
    "modal-noise-mode-btn",
    "modal-trim-mode-btn",
    "modal-insert-mode-btn",
    "modal-processing-progress",
    "modal-processing-title",
    "modal-processing-label",
    "modal-processing-fill",
    "modal-skipped",
    "overview-list",
    "trim-sample-modal",
    "close-trim-sample-modal-btn",
    "trim-sample-manager-summary",
    "reload-trim-samples-btn",
    "remove-selected-trim-samples-btn",
    "trim-sample-list",
    "toast",
  ];
  ids.forEach((id) => {
    dom[toCamel(id)] = document.getElementById(id);
  });
}

function ensureTrimDetectModeControl() {
  if (dom.trimModelPrecisionSelect) return;
  if (!dom.saveMarginsBtn) return;
  const marginGrid = dom.saveMarginsBtn.closest(".margin-grid");
  if (!marginGrid) return;

  const field = document.createElement("label");
  field.className = "field field--compact";
  field.innerHTML = `
    <span>裁剪模型精度</span>
    <select id="trim-model-precision-select">
      <option value="normal">普通精度（推荐）</option>
      <option value="high">高精度（较慢，需复核）</option>
    </select>
  `;
  marginGrid.insertBefore(field, dom.saveMarginsBtn);
  dom.trimModelPrecisionSelect = field.querySelector("#trim-model-precision-select");
}

function loadClientSettings() {
  try {
    const raw = window.localStorage.getItem(CLIENT_SETTINGS_KEY);
    if (!raw) return;
    const payload = JSON.parse(raw);
    const zoom = Number(payload?.overviewZoom);
    if (Number.isFinite(zoom)) {
      app.overviewZoom = clamp(zoom, 1, 10);
    }
  } catch (error) {
    console.warn("Failed to load client settings", error);
  }
}

function saveClientSettings() {
  try {
    window.localStorage.setItem(
      CLIENT_SETTINGS_KEY,
      JSON.stringify({
        overviewZoom: currentOverviewZoom(),
      })
    );
  } catch (error) {
    console.warn("Failed to save client settings", error);
  }
}

function toCamel(id) {
  return id.replace(/-([a-z])/g, (_, s) => s.toUpperCase());
}

function bindEvents() {
  dom.importFilesBtn.addEventListener("click", () => callApi("/api/dialog/import-files", {}));
  dom.importFolderBtn.addEventListener("click", () => callApi("/api/dialog/import-folder", {}));
  dom.openOutputBtn.addEventListener("click", () => callApi("/api/output/open", {}, { silent: true }));
  dom.exitAppBtn?.addEventListener("click", exitApplication);
  dom.selectOutputBtn.addEventListener("click", async () => {
    const result = await callApi("/api/dialog/select-output-dir", {});
    if (result?.path) {
      dom.outputDirInput.value = result.path;
      refreshState(true);
    }
  });
  dom.outputDirInput.addEventListener("change", () =>
    callApi("/api/settings/output-dir", { path: dom.outputDirInput.value.trim() })
  );
  dom.excelSourceBtn.addEventListener("click", async () => {
    const result = await callApi("/api/dialog/select-excel-source", {});
    if (result?.path) {
      dom.excelSourceInput.value = result.path;
      refreshState(true);
    }
  });
  bindExcelPathInput(dom.excelSourceInput, "source_path");
  dom.excelQaTemplateSelect.addEventListener("change", () =>
    callApi("/api/excel/paths", { qa_template_key: dom.excelQaTemplateSelect.value })
  );
  dom.excelProcessBtn.addEventListener("click", async () => {
    const result = await callApi("/api/excel/process", {});
    if (result !== undefined) {
      toast("Excel 话术回填任务已开始，完成后会在下方显示输出文件。");
    }
  });
  const saveTrimSettings = (silent = false) =>
    callApi(
      "/api/settings/trim-margins",
      {
        lead_ms: Number(dom.trimLeadInput.value || 0),
        tail_ms: Number(dom.trimTailInput.value || 0),
        trim_model_precision: dom.trimModelPrecisionSelect?.value || "normal",
        trim_sample_guided_enabled: Boolean(dom.trimSampleGuidedToggle?.checked),
      },
      { silent }
    );
  dom.saveMarginsBtn.addEventListener("click", () => saveTrimSettings(false));
  if (dom.trimModelPrecisionSelect) {
    dom.trimModelPrecisionSelect.addEventListener("change", () => saveTrimSettings(true));
  }
  if (dom.trimSampleGuidedToggle) {
    dom.trimSampleGuidedToggle.addEventListener("change", () => saveTrimSettings(true));
  }
  dom.manageTrimSamplesBtn?.addEventListener("click", openTrimSampleManager);
  dom.closeTrimSampleModalBtn?.addEventListener("click", closeTrimSampleManager);
  dom.trimSampleModal?.addEventListener("click", (event) => {
    if (event.target === dom.trimSampleModal || event.target.classList.contains("modal__backdrop")) {
      closeTrimSampleManager();
    }
  });
  dom.reloadTrimSamplesBtn?.addEventListener("click", loadTrimSampleList);
  dom.removeSelectedTrimSamplesBtn?.addEventListener("click", removeSelectedTrimSamples);
  [dom.modalNoiseModeBtn, dom.modalTrimModeBtn, dom.modalInsertModeBtn].forEach((button) => {
    button?.addEventListener("click", () => setOverviewSelectionMode(button.dataset.selectionMode || "noise"));
  });
  [dom.trimLeadInput, dom.trimTailInput].forEach((input) => {
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        dom.saveMarginsBtn.click();
      }
    });
  });
  dom.removeSelectedBtn.addEventListener("click", () =>
    callApi("/api/tasks/remove", { task_ids: [...app.selectedTaskIds] })
  );
  dom.clearAllBtn.addEventListener("click", () => callApi("/api/tasks/clear", {}));
  dom.convertBtn.addEventListener("click", () => startProcess("convert"));
  dom.retryBtn.addEventListener("click", () => callApi("/api/process/retry-failed", {}));
  dom.exportBtn.addEventListener("click", async () => {
    const result = await callApi("/api/export", {});
    if (result?.saved && result?.path) {
      toast(`结果已导出到：${result.path}`);
    }
  });
  dom.selectAllCheckbox.addEventListener("change", () => toggleSelectAll(dom.selectAllCheckbox.checked));
  dom.openSourceOverviewBtn.addEventListener("click", () => openOverviewTab("source"));
  dom.openConvertedOverviewBtn.addEventListener("click", () => openOverviewTab("converted"));
  dom.closeModalBtn.addEventListener("click", closeOverviewModal);
  dom.overviewModal.addEventListener("click", (event) => {
    if (event.target === dom.overviewModal || event.target.classList.contains("modal__backdrop")) {
      closeOverviewModal();
    }
  });
  dom.gainModeSelect.addEventListener("change", () => {
    updateGainFields();
    updateGainLabels();
  });
  dom.waveZoomInput.addEventListener("input", () => {
    app.overviewZoom = clamp(Number(dom.waveZoomInput.value || 100) / 100, 1, 10);
    updateWaveZoomLabel();
    applyOverviewWaveformPresentation();
  });
  [dom.silenceLeadInput, dom.silenceTailInput, dom.silenceInsertInput].forEach((input) => {
    input.addEventListener("change", saveSilencePadding);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        saveSilencePadding();
      }
    });
  });
  dom.modalBatchGainBtn.addEventListener("click", () => {
    if (!app.modalData) return;
    const taskIds = app.modalData.items.map((item) => item.task_id);
    callApi("/api/gain/batch", { task_ids: taskIds, options: collectGainOptions() }).then(() => {
      app.overviewReloadPending = true;
    });
  });
  dom.modalBatchNoiseBtn.addEventListener("click", () => {
    if (!app.modalData) return;
    const taskIds = app.modalData.items
      .filter((item) => item.allow_noise_profile)
      .map((item) => item.task_id);
    callApi("/api/noise-reduce/batch", { task_ids: taskIds }).then(() => {
      app.overviewReloadPending = true;
    });
  });
  dom.modalBatchSmartNoiseBtn.addEventListener("click", () => {
    if (!app.modalData) return;
    const taskIds = app.modalData.items
      .filter((item) => item.allow_noise_profile)
      .map((item) => item.task_id);
    callApi("/api/noise-reduce/smart-batch", { task_ids: taskIds }).then(() => {
      app.overviewReloadPending = true;
    });
  });
  dom.modalPreviewSmartTrimBtn.addEventListener("click", async () => {
    if (!app.modalData || app.modalMode !== "converted") return;
    const taskIds = app.modalData.items
      .filter((item) => item.allow_trim_selection)
      .map((item) => item.task_id);
    if (!taskIds.length) {
      toast("当前没有可预览智能裁剪范围的任务。");
      return;
    }
    const total = taskIds.length;
    let done = 0;
    let previewedCount = 0;
    let skippedCount = 0;
    setSmartTrimPreviewProgress(done, total, true);
    await callApi("/api/trim/preview-smart-clear", {}, { silent: true, quietError: true });
    try {
      for (const taskId of taskIds) {
        const result = await callApi(
          "/api/trim/preview-smart-batch",
          { task_ids: [taskId], replace_existing: false },
          { silent: true, quietError: true }
        );
        if (result) {
          previewedCount += Number(result.previewed_count || 0);
          skippedCount += Number(result.skipped?.length || 0);
        } else {
          skippedCount += 1;
        }
        done += 1;
        setSmartTrimPreviewProgress(done, total, true);
      }
      await loadOverview(app.modalMode);
      if (previewedCount > 0 || skippedCount > 0) {
        toast(
          skippedCount > 0
            ? `已预览 ${previewedCount} 条智能裁剪范围，${skippedCount} 条失败。`
            : `已预览 ${previewedCount} 条智能裁剪范围。`
        );
      }
    } finally {
      setSmartTrimPreviewProgress(done, total, false);
    }
  });
  dom.modalBatchTrimBtn.addEventListener("click", () => {
    const payload = collectBatchTrimPayload();
    if (!payload.length) {
      toast("当前没有可批量应用的裁剪选区。");
      return;
    }
    callApi("/api/trim/batch", { items: payload }).then(() => {
      app.overviewReloadPending = true;
    });
  });
  dom.overviewModal.addEventListener(
    "wheel",
    (event) => {
      if (!event.altKey || dom.overviewModal.classList.contains("hidden")) {
        return;
      }
      event.preventDefault();
      const delta = Number(event.deltaY || 0);
      if (!delta) return;
      adjustOverviewZoom(delta > 0 ? -0.25 : 0.25);
    },
    { passive: false }
  );
  window.addEventListener("resize", () => {
    applyOverviewWaveformPresentation();
  });
  window.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && dom.trimSampleModal && !dom.trimSampleModal.classList.contains("hidden")) {
      closeTrimSampleManager();
      return;
    }
    if (event.key === "Escape" && !dom.overviewModal.classList.contains("hidden")) {
      closeOverviewModal();
    }
  });
}

function setSmartTrimPreviewProgress(done, total, running) {
  if (!dom.modalPreviewSmartTrimBtn) return;
  app.smartTrimPreviewRunning = running;
  if (running) {
    dom.modalPreviewSmartTrimBtn.disabled = true;
    dom.modalPreviewSmartTrimBtn.textContent = SMART_TRIM_PREVIEW_LABEL;
    setLocalOverviewProgress("预览智能裁剪范围", done, total);
    return;
  }
  dom.modalPreviewSmartTrimBtn.textContent = SMART_TRIM_PREVIEW_LABEL;
  dom.modalPreviewSmartTrimBtn.disabled = false;
  clearLocalOverviewProgress();
}

function activateStandaloneOverview() {
  const rawMode = new URLSearchParams(window.location.search).get("overview") || "source";
  const mode = rawMode === "trimmed" ? "converted" : rawMode;
  if (dom.pageShell) {
    dom.pageShell.classList.add("hidden");
  }
  document.body.classList.add("body--overview");
  dom.overviewModal.classList.add("modal--standalone");
  openOverview(mode);
}

function bindExcelPathInput(input, fieldName) {
  input.addEventListener("change", () => {
    callApi("/api/excel/paths", { [fieldName]: input.value.trim() });
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      callApi("/api/excel/paths", { [fieldName]: input.value.trim() });
    }
  });
}

function openOverviewTab(mode) {
  const safeMode = mode === "trimmed" ? "converted" : mode;
  const targetUrl = new URL(window.location.href);
  targetUrl.search = "";
  targetUrl.searchParams.set("overview", safeMode);
  const link = document.createElement("a");
  link.href = targetUrl.toString();
  link.target = "_blank";
  link.rel = "noopener";
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

async function refreshState(forceOverviewReload = false) {
  try {
    const response = await fetch("/api/state", { cache: "no-store" });
    if (!response.ok) throw new Error(`状态读取失败：${response.status}`);
    const snapshot = await response.json();
    const previousBusy = app.lastBusyState;
    app.snapshot = snapshot;
    app.lastBusyState = Boolean(snapshot.busy);
    syncFormValues(snapshot);
    renderTasks(snapshot.tasks || []);
    renderCounts(snapshot.counts || {});
    renderStatus(snapshot);
    renderLogs(snapshot.logs || []);
    updateControlState(snapshot);
    renderOverviewProcessingProgress(snapshot);
    if (dom.overviewModal && !dom.overviewModal.classList.contains("hidden")) {
      if (forceOverviewReload || app.overviewReloadPending || (previousBusy && !snapshot.busy)) {
        app.overviewReloadPending = false;
        await loadOverview(app.modalMode);
      }
    }
  } catch (error) {
    console.error(error);
    toast(String(error.message || error));
  }
}

function syncFormValues(snapshot) {
  const excel = snapshot.excel || {};
  renderQaTemplateOptions(excel);
  if (document.activeElement !== dom.outputDirInput) {
    dom.outputDirInput.value = snapshot.output_dir || "";
  }
  if (document.activeElement !== dom.excelSourceInput) {
    dom.excelSourceInput.value = excel.source_path || "";
  }
  if (document.activeElement !== dom.excelQaTemplateSelect) {
    dom.excelQaTemplateSelect.value = excel.qa_template_key || "";
  }
  if (document.activeElement !== dom.trimLeadInput) {
    dom.trimLeadInput.value = snapshot.trim_lead_ms ?? 50;
  }
  if (document.activeElement !== dom.trimTailInput) {
    dom.trimTailInput.value = snapshot.trim_tail_ms ?? 50;
  }
  if (dom.trimModelPrecisionSelect && document.activeElement !== dom.trimModelPrecisionSelect) {
    dom.trimModelPrecisionSelect.value = snapshot.trim_model_precision || "normal";
  }
  if (dom.trimSampleGuidedToggle && document.activeElement !== dom.trimSampleGuidedToggle) {
    const status = snapshot.trim_sample_status || {};
    dom.trimSampleGuidedToggle.checked = Boolean(
      snapshot.trim_sample_guided_enabled ?? status.guided_config_enabled
    );
  }
  renderTrimSampleGuidanceStatus(snapshot.trim_sample_status, snapshot.trim_model_precision);
  if (document.activeElement !== dom.silenceLeadInput) {
    dom.silenceLeadInput.value = snapshot.silence_lead_ms ?? 300;
  }
  if (document.activeElement !== dom.silenceTailInput) {
    dom.silenceTailInput.value = snapshot.silence_tail_ms ?? 300;
  }
  if (document.activeElement !== dom.silenceInsertInput) {
    dom.silenceInsertInput.value = snapshot.silence_insert_ms ?? 300;
  }
  renderExcelPanel(excel);
  updateSilenceLabels();
}

function renderQaTemplateOptions(excel) {
  if (!dom.excelQaTemplateSelect) return;
  const options = excel?.qa_template_options || [];
  const selectedKey = excel?.qa_template_key || "";
  dom.excelQaTemplateSelect.innerHTML = options.length
    ? options
        .map((option) => {
          const selected = option.key === selectedKey ? " selected" : "";
          return `<option value="${escapeHtml(option.key)}"${selected}>${escapeHtml(option.label)}</option>`;
        })
        .join("")
    : '<option value="">无可用 QA 模板</option>';
}

function renderEnhancementStatus(status) {
  void status;
}

function renderExcelPanel(excel) {
  if (!dom.excelResultSummary) return;
  if (!excel?.builtin_templates_ready) {
    dom.excelResultSummary.classList.remove("hidden");
    dom.excelResultSummary.textContent = "系统内置模板缺失，当前无法生成 QA 表和导入模板表。";
    clearExcelEndingWarnings();
    dom.excelResultFiles.classList.add("hidden");
    return;
  }
  if (excel?.busy) {
    dom.excelResultSummary.classList.remove("hidden");
    dom.excelResultSummary.textContent = "Excel 话术回填处理中，完成后会在这里显示匹配摘要和输出文件。";
    clearExcelEndingWarnings();
    dom.excelResultFiles.classList.add("hidden");
    return;
  }

  const result = excel?.result;
  if (!result) {
    if (excel?.qa_template_label) {
      dom.excelResultSummary.classList.remove("hidden");
      dom.excelResultSummary.textContent = `当前 QA 模板：${excel.qa_template_label}。`;
    } else {
      dom.excelResultSummary.classList.add("hidden");
      dom.excelResultSummary.textContent = "";
    }
    dom.excelResultFiles.classList.add("hidden");
    clearExcelEndingWarnings();
    dom.excelQaOutput.textContent = "";
    dom.excelImportOutput.textContent = "";
    return;
  }
  dom.excelResultSummary.classList.remove("hidden");

  const importSheets = result.import_result?.sheet_results || [];
  const importMatched = importSheets.reduce((sum, item) => sum + Number(item?.matched_keys || 0), 0);
  const importUnmatched = importSheets.reduce((sum, item) => sum + Number(item?.unmatched_keys?.length || 0), 0);
  const truncated = importSheets.reduce((sum, item) => sum + Number(item?.truncated_items || 0), 0)
    + Number(result.qa_result?.truncated_items || 0);
  const qaMatched = Number(result.qa_result?.matched_keys || 0);
  const qaUnmatched = Number(result.qa_result?.unmatched_keys?.length || 0);
  const summaryParts = [];
  if (excel?.qa_template_label) {
    summaryParts.push(`QA 模板 ${excel.qa_template_label}`);
  }
  summaryParts.push(`流程模块匹配 ${importMatched} 项`, `QA 匹配 ${qaMatched} 项`);
  if (importUnmatched || qaUnmatched) {
    summaryParts.push(`未匹配 ${importUnmatched + qaUnmatched} 项`);
  }
  if (truncated) {
    summaryParts.push(`超出目标列数 ${truncated} 条`);
  }

  dom.excelResultSummary.textContent = summaryParts.join(" | ");
  renderExcelEndingWarnings(result.ending_phrase_warnings || []);
  dom.excelQaOutput.textContent = result.qa_output_path || "";
  dom.excelImportOutput.textContent = result.import_output_path || "";
  dom.excelResultFiles.classList.remove("hidden");
}

function clearExcelEndingWarnings() {
  if (!dom.excelEndingWarnings) return;
  dom.excelEndingWarnings.classList.add("hidden");
  dom.excelEndingWarnings.innerHTML = "";
}

function renderExcelEndingWarnings(warnings) {
  if (!dom.excelEndingWarnings) return;
  if (!warnings?.length) {
    clearExcelEndingWarnings();
    return;
  }

  const rows = warnings.map((item) => {
    const phrases = Array.isArray(item.matched_phrases) ? item.matched_phrases.join("、") : "";
    const variantText = Number(item.variant_index || 0) > 1 ? ` 话术${item.variant_index}` : "";
    const name = item.name ? ` ${item.name}` : "";
    const preview = compactText(item.text || "", 90);
    return `
      <li>
        <strong>第${escapeHtml(item.record_no || "")}条${escapeHtml(name)}${escapeHtml(variantText)}</strong>
        <span>包含：${escapeHtml(phrases)}</span>
        ${preview ? `<em>${escapeHtml(preview)}</em>` : ""}
      </li>
    `;
  });

  dom.excelEndingWarnings.innerHTML = `
    <div class="excel-ending-warnings__title">结束语检测：以下通用话术疑似带挂断语义</div>
    <ul>${rows.join("")}</ul>
  `;
  dom.excelEndingWarnings.classList.remove("hidden");
}

function compactText(text, maxLength) {
  const value = String(text || "").trim();
  return value.length > maxLength ? `${value.slice(0, maxLength)}...` : value;
}

function renderTasks(tasks) {
  const validSelected = new Set();
  const rows = tasks.map((task) => {
    if (app.selectedTaskIds.has(task.task_id)) validSelected.add(task.task_id);
    return renderTaskRow(task);
  });
  app.selectedTaskIds = validSelected;
  dom.taskTableBody.innerHTML = rows.join("");
  dom.taskTableBody.querySelectorAll("input[data-task-id]").forEach((checkbox) => {
    checkbox.addEventListener("change", () => {
      const { taskId } = checkbox.dataset;
      if (checkbox.checked) app.selectedTaskIds.add(taskId);
      else app.selectedTaskIds.delete(taskId);
      syncSelectionUI();
    });
  });
  syncSelectionUI();
}

function renderTaskRow(task) {
  const metadata = task.metadata || {};
  const isSelected = app.selectedTaskIds.has(task.task_id);
  const statusClass = task.status === "失败"
    ? "status-pill is-failed"
    : task.output_name_conflict
      ? "status-pill is-warning"
      : "status-pill";
  const conflictText = task.output_name_conflict
    ? `同名冲突：${(task.output_conflict_with || []).join("、") || "同批任务"}`
    : "";
  const messageText = task.error_message || conflictText || "—";
  const steps = Array.isArray(task.processing_steps) && task.processing_steps.length
    ? task.processing_steps.join(" / ")
    : "—";
  return `
    <tr class="${isSelected ? "is-selected" : ""}">
      <td class="checkbox-col">
        <input type="checkbox" data-task-id="${task.task_id}" ${isSelected ? "checked" : ""}>
      </td>
      <td><div class="task-name">${escapeHtml(task.file_name)}</div></td>
      <td>${escapeHtml(metadata.file_format || "—")}</td>
      <td>${formatDuration(metadata.duration_seconds || 0)}</td>
      <td>${metadata.sample_rate || 0}</td>
      <td>${metadata.channels || 0}</td>
      <td><span class="${statusClass}">${escapeHtml(task.status || "待处理")}</span></td>
      <td><div class="task-output">${escapeHtml(task.final_output_name || "—")}</div></td>
      <td>${escapeHtml(steps)}</td>
      <td class="${task.error_message ? "task-error" : task.output_name_conflict ? "task-warning" : ""}">
        ${escapeHtml(messageText)}
      </td>
    </tr>
  `;
}

function syncSelectionUI() {
  const total = app.snapshot?.tasks?.length || 0;
  const selected = app.selectedTaskIds.size;
  const conflicts = app.snapshot?.counts?.conflicts || 0;
  dom.selectAllCheckbox.checked = total > 0 && selected === total;
  dom.selectAllCheckbox.indeterminate = selected > 0 && selected < total;
  dom.taskSummary.textContent = total
    ? `共 ${total} 条任务，当前选中 ${selected} 条${conflicts ? `，同名冲突 ${conflicts} 条` : ""}`
    : "当前暂无任务";
  dom.taskTableBody.querySelectorAll("tr").forEach((row, index) => {
    const checkbox = row.querySelector("input[data-task-id]");
    row.classList.toggle("is-selected", Boolean(checkbox?.checked));
  });
}

function toggleSelectAll(checked) {
  const tasks = app.snapshot?.tasks || [];
  app.selectedTaskIds = checked ? new Set(tasks.map((task) => task.task_id)) : new Set();
  renderTasks(tasks);
}

function renderCounts(counts) {
  dom.totalCount.textContent = counts.total ?? 0;
  dom.convertedCount.textContent = counts.converted ?? 0;
  dom.trimmedCount.textContent = counts.trimmed ?? 0;
  dom.failedCount.textContent = counts.failed ?? 0;
  const total = counts.total ?? 0;
  dom.openSourceOverviewBtn.disabled = total <= 0;
  dom.openConvertedOverviewBtn.disabled = (counts.converted ?? 0) <= 0;
  const conflicts = counts.conflicts ?? 0;
  dom.overviewHint.textContent = conflicts > 0
    ? `当前有 ${conflicts} 条同名输出冲突，请分批处理或移除重复项。`
    : total
    ? "转换后总览用于复核与精修，可按需执行降噪、增幅和裁剪。"
    : "请先导入任务，随后即可打开任意波形总览。";
}

function renderStatus(snapshot) {
  dom.statusText.textContent = snapshot.status_text || "准备就绪";
  const current = snapshot.progress_current || 0;
  const total = snapshot.progress_total || 0;
  dom.progressLabel.textContent = `${current} / ${total}`;
  const ratio = total > 0 ? Math.min(1, current / total) : 0;
  dom.progressFill.style.width = `${ratio * 100}%`;
}

function renderOverviewProcessingProgress(snapshot) {
  if (!dom.modalProcessingProgress) return;
  const mode = app.modalMode || "";
  if (mode === "converted" && app.localOverviewProgress) {
    const progress = app.localOverviewProgress;
    const current = Math.max(0, Number(progress.current || 0));
    const total = Math.max(0, Number(progress.total || 0));
    const ratio = total > 0 ? clamp(current / total, 0, 1) : 0;
    renderOverviewProgressBar(
      progress.title || "处理中",
      total > 0 ? `${current} / ${total}` : "处理中",
      ratio
    );
    return;
  }

  const busyKind = String(snapshot?.busy_kind || "");
  const visibleKinds = new Set(["gain", "noise", "smart-noise", "trim-batch", "process"]);
  const shouldShow = (
    mode === "converted"
    && Boolean(snapshot?.busy)
    && visibleKinds.has(busyKind)
  );
  dom.modalProcessingProgress.classList.toggle("hidden", !shouldShow);
  if (!shouldShow) {
    dom.modalProcessingFill.style.width = "0%";
    dom.modalProcessingTitle.textContent = "";
    dom.modalProcessingLabel.textContent = "";
    return;
  }

  const current = Math.max(0, Number(snapshot.progress_current || 0));
  const total = Math.max(0, Number(snapshot.progress_total || 0));
  const ratio = total > 0 ? clamp(current / total, 0, 1) : 0;
  renderOverviewProgressBar(
    snapshot.status_text || overviewProgressTitle(busyKind),
    total > 0 ? `${current} / ${total}` : "处理中",
    ratio
  );
}

function renderOverviewProgressBar(title, label, ratio) {
  dom.modalProcessingProgress.classList.remove("hidden");
  dom.modalProcessingTitle.textContent = title || "处理中";
  dom.modalProcessingLabel.textContent = label || "处理中";
  dom.modalProcessingFill.style.width = `${ratio * 100}%`;
}

function setLocalOverviewProgress(title, current, total) {
  app.localOverviewProgress = {
    title,
    current: Math.max(0, Number(current || 0)),
    total: Math.max(0, Number(total || 0)),
  };
  renderOverviewProcessingProgress(app.snapshot || {});
}

function clearLocalOverviewProgress() {
  app.localOverviewProgress = null;
  renderOverviewProcessingProgress(app.snapshot || {});
}

async function runOverviewCurrentOperation(title, operation, { reload = true } = {}) {
  setLocalOverviewProgress(title, 0, 1);
  await new Promise((resolve) => requestAnimationFrame(resolve));
  try {
    const result = await operation();
    if (result !== undefined) {
      setLocalOverviewProgress(title, 1, 1);
      if (reload) {
        await loadOverview(app.modalMode);
      }
    }
    return result;
  } finally {
    clearLocalOverviewProgress();
  }
}

function overviewProgressTitle(busyKind) {
  const labels = {
    gain: "音量增幅中",
    noise: "降噪处理中",
    "smart-noise": "智能降噪中",
    "trim-batch": "批量裁剪中",
    process: "音频处理中",
  };
  return labels[busyKind] || "处理中";
}

function renderLogs(logs) {
  const nearBottom =
    dom.logList.scrollHeight - (dom.logList.scrollTop + dom.logList.clientHeight) <= 24;
  dom.logList.innerHTML = logs
    .slice(-80)
    .map(
      (entry) => `
      <article class="log-entry">
        <div class="log-time">${escapeHtml(entry.time || "--:--:--")}</div>
        <div>${escapeHtml(entry.message || "")}</div>
      </article>
    `
    )
    .join("");
  if (nearBottom) {
    dom.logList.scrollTop = dom.logList.scrollHeight;
  }
}

function updateControlState(snapshot) {
  const busy = Boolean(snapshot.busy);
  [
    dom.importFilesBtn,
    dom.importFolderBtn,
    dom.removeSelectedBtn,
    dom.clearAllBtn,
    dom.selectOutputBtn,
    dom.convertBtn,
    dom.retryBtn,
    dom.exportBtn,
    dom.saveMarginsBtn,
    dom.manageTrimSamplesBtn,
    dom.trimSampleGuidedToggle,
    dom.excelSourceBtn,
    dom.excelProcessBtn,
    dom.modalPreviewSmartTrimBtn,
    dom.reloadTrimSamplesBtn,
  ].forEach((button) => {
    if (button) button.disabled = busy;
  });
  syncTrimSampleSelection();
  if (dom.modalPreviewSmartTrimBtn && app.smartTrimPreviewRunning) {
    dom.modalPreviewSmartTrimBtn.disabled = true;
  }
  dom.trimLeadInput.disabled = busy;
  dom.trimTailInput.disabled = busy;
  if (dom.trimModelPrecisionSelect) {
    dom.trimModelPrecisionSelect.disabled = busy;
  }
  if (dom.trimSampleGuidedToggle) {
    dom.trimSampleGuidedToggle.disabled = busy;
  }
  dom.silenceLeadInput.disabled = busy || app.modalMode !== "converted";
  dom.silenceTailInput.disabled = busy || app.modalMode !== "converted";
  dom.silenceInsertInput.disabled = busy || app.modalMode !== "converted";
  dom.excelSourceInput.disabled = busy;
  dom.excelQaTemplateSelect.disabled = busy || !(app.snapshot?.excel?.qa_template_options || []).length;
}

async function saveSilencePadding() {
  await callApi("/api/settings/silence-padding", {
    lead_ms: Number(dom.silenceLeadInput.value || 0),
    tail_ms: Number(dom.silenceTailInput.value || 0),
    insert_ms: Number(dom.silenceInsertInput.value || 0),
  });
  updateSilenceLabels();
}

async function startProcess(action) {
  const trimSaved = await callApi(
    "/api/settings/trim-margins",
    {
      lead_ms: Number(dom.trimLeadInput.value || 0),
      tail_ms: Number(dom.trimTailInput.value || 0),
      trim_model_precision: dom.trimModelPrecisionSelect?.value || "normal",
      trim_sample_guided_enabled: Boolean(dom.trimSampleGuidedToggle?.checked),
    },
    { silent: true }
  );
  if (trimSaved === undefined) return;
  await callApi("/api/process", {
    action,
    task_ids: [...app.selectedTaskIds],
  });
}

async function callApi(url, payload, options = {}) {
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const result = await response.json();
    if (!response.ok || result.ok === false) {
      throw new Error(result.error || `请求失败：${response.status}`);
    }
    if (!options.silent) {
      refreshState(false);
    }
    return result.data;
  } catch (error) {
    console.error(error);
    if (!options.quietError) {
      toast(String(error.message || error));
    }
    return undefined;
  }
}

async function exitApplication() {
  if (!window.confirm("确认退出程序？当前正在运行的本地服务会停止。")) return;
  window.clearInterval(app.pollingTimer);
  stopCurrentOverviewAudio();
  try {
    await fetch("/api/app/exit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
      cache: "no-store",
    });
  } catch (error) {
    console.warn("Exit request finished without response", error);
  }
  showApplicationClosedPage();
  window.setTimeout(() => {
    window.open("", "_self");
    window.close();
  }, 120);
}

function showApplicationClosedPage() {
  document.body.classList.add("body--closing");
  document.body.innerHTML = `
    <main class="exit-screen">
      <h1>程序已退出</h1>
      <p>如果浏览器没有自动关闭此页面，可以直接关闭当前窗口。</p>
    </main>
  `;
}

function openTrimSampleManager() {
  app.selectedTrimSampleIds.clear();
  if (!dom.trimSampleModal) return;
  dom.trimSampleModal.classList.remove("hidden");
  loadTrimSampleList();
}

function closeTrimSampleManager() {
  if (!dom.trimSampleModal) return;
  dom.trimSampleModal.classList.add("hidden");
  app.selectedTrimSampleIds.clear();
  syncTrimSampleSelection();
}

async function loadTrimSampleList() {
  if (!dom.trimSampleList) return;
  app.trimSampleManagerBusy = true;
  syncTrimSampleSelection();
  dom.trimSampleList.innerHTML = `<div class="trim-sample-list__empty">正在加载样本...</div>`;
  try {
    const response = await fetch("/api/trim-samples/list", { cache: "no-store" });
    const result = await response.json();
    if (!response.ok || result.ok === false) {
      throw new Error(result.error || `请求失败：${response.status}`);
    }
    const data = result.data || {};
    renderTrimSampleList(data.samples || []);
    renderTrimSampleManagerSummary(data);
    if (data.status && app.snapshot?.trim_model_precision === "high") {
      updateTrimSampleStatusInOverview(data.status);
    }
  } catch (error) {
    console.error(error);
    dom.trimSampleList.innerHTML = `<div class="trim-sample-list__empty">样本读取失败：${escapeHtml(error.message || error)}</div>`;
    toast(String(error.message || error));
  } finally {
    app.trimSampleManagerBusy = false;
    syncTrimSampleSelection();
  }
}

function renderTrimSampleManagerSummary(data) {
  if (!dom.trimSampleManagerSummary) return;
  const status = data?.status || {};
  const positive = Number(status.positive_count || 0);
  const negative = Number(status.negative_count || 0);
  const total = Number(data?.total_count ?? positive + negative);
  const enabledText = status.enabled ? "已启用" : "未启用";
  dom.trimSampleManagerSummary.textContent = `共 ${total} 条 | 正样本 ${positive} | 负样本 ${negative} | ${enabledText}`;
}

function renderTrimSampleList(samples) {
  if (!dom.trimSampleList) return;
  const sampleIds = new Set(samples.map((sample) => String(sample.sample_id || "")));
  [...app.selectedTrimSampleIds].forEach((sampleId) => {
    if (!sampleIds.has(sampleId)) {
      app.selectedTrimSampleIds.delete(sampleId);
    }
  });
  if (!samples.length) {
    dom.trimSampleList.innerHTML = `<div class="trim-sample-list__empty">暂无可移除的裁剪样本。</div>`;
    syncTrimSampleSelection();
    return;
  }
  dom.trimSampleList.innerHTML = samples
    .map((sample) => {
      const sampleId = String(sample.sample_id || "");
      const labelClass = sample.label === "positive" ? "is-positive" : "is-negative";
      const checked = app.selectedTrimSampleIds.has(sampleId) ? " checked" : "";
      const missingClass = sample.exists ? "" : " is-missing";
      const rangeText = `${formatAxisTime(sample.start_ms)} - ${formatAxisTime(sample.end_ms)}`;
      const durationText = `${Number(sample.duration_ms || 0)} ms`;
      const sourceText = sample.source_name || sample.source_file || "未知来源";
      const fileText = sample.segment_path || sample.segment_file || "样本文件不存在";
      return `
        <label class="trim-sample-item${missingClass}">
          <input type="checkbox" data-sample-id="${escapeHtml(sampleId)}"${checked}>
          <div class="trim-sample-item__main">
            <div class="trim-sample-item__top">
              <span class="trim-sample-item__label ${labelClass}">${escapeHtml(sample.label_text || "样本")}</span>
              <strong>${escapeHtml(sourceText)}</strong>
              <span>${escapeHtml(formatSampleTimestamp(sample.created_at))}</span>
            </div>
            <div class="trim-sample-item__meta">
              <span>${escapeHtml(rangeText)}</span>
              <span>${escapeHtml(durationText)}</span>
              <span>${sample.exists ? "文件正常" : "文件缺失"}</span>
            </div>
            <div class="trim-sample-item__path">${escapeHtml(fileText)}</div>
          </div>
        </label>
      `;
    })
    .join("");
  dom.trimSampleList.querySelectorAll('input[type="checkbox"][data-sample-id]').forEach((input) => {
    input.addEventListener("change", () => {
      const sampleId = input.dataset.sampleId || "";
      if (!sampleId) return;
      if (input.checked) {
        app.selectedTrimSampleIds.add(sampleId);
      } else {
        app.selectedTrimSampleIds.delete(sampleId);
      }
      syncTrimSampleSelection();
    });
  });
  syncTrimSampleSelection();
}

async function removeSelectedTrimSamples() {
  const sampleIds = [...app.selectedTrimSampleIds];
  if (!sampleIds.length) return;
  if (!window.confirm(`确认移除选中的 ${sampleIds.length} 条裁剪样本？`)) return;
  app.trimSampleManagerBusy = true;
  syncTrimSampleSelection();
  try {
    const result = await callApi(
      "/api/trim-samples/remove",
      { sample_ids: sampleIds },
      { silent: true }
    );
    if (result === undefined) return;
    app.selectedTrimSampleIds.clear();
    if (app.snapshot?.trim_model_precision === "high") {
      updateTrimSampleStatusInOverview(result);
    }
    toast(`已移除 ${result.removed_count || 0} 条样本，删除 ${result.deleted_file_count || 0} 个文件。`);
    await loadTrimSampleList();
    await refreshState(false);
  } finally {
    app.trimSampleManagerBusy = false;
    syncTrimSampleSelection();
  }
}

function syncTrimSampleSelection() {
  if (!dom.removeSelectedTrimSamplesBtn) return;
  const selectedCount = app.selectedTrimSampleIds.size;
  dom.removeSelectedTrimSamplesBtn.textContent = selectedCount > 0 ? `移除选中 (${selectedCount})` : "移除选中";
  dom.removeSelectedTrimSamplesBtn.disabled =
    Boolean(app.snapshot?.busy) || app.trimSampleManagerBusy || selectedCount === 0;
}

function formatSampleTimestamp(value) {
  if (!value) return "未知时间";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return String(value);
  }
  return date.toLocaleString("zh-CN", { hour12: false });
}

function formatDuration(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds || 0)));
  const hh = Math.floor(total / 3600);
  const mm = Math.floor((total % 3600) / 60);
  const ss = total % 60;
  return hh > 0
    ? `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`
    : `${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
}

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function toast(message) {
  if (!message) return;
  dom.toast.textContent = message;
  dom.toast.classList.remove("hidden");
  window.clearTimeout(dom.toast.__hideTimer);
  dom.toast.__hideTimer = window.setTimeout(() => dom.toast.classList.add("hidden"), 3200);
}

function formatAxisTime(ms) {
  const safeMs = Math.max(0, Number(ms || 0));
  const totalMs = Math.round(safeMs);
  const totalSeconds = Math.floor(totalMs / 1000);
  const milliseconds = totalMs % 1000;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}.${String(milliseconds).padStart(3, "0")}`;
}

function resolveRulerStep(durationMs) {
  const safeDuration = Math.max(1, Number(durationMs || 0));
  const rawStep = safeDuration / 6;
  const candidates = [100, 200, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000];
  return candidates.find((candidate) => candidate >= rawStep) || Math.ceil(rawStep / 60000) * 60000;
}

function buildRulerTicks(durationMs) {
  const safeDuration = Math.max(1, Number(durationMs || 0));
  const ticks = [];
  const wholeSeconds = Math.floor(safeDuration / 1000);
  for (let second = 0; second <= wholeSeconds; second += 1) {
    ticks.push(second * 1000);
  }
  if (ticks[ticks.length - 1] !== safeDuration) {
    ticks.push(safeDuration);
  }
  return ticks.map((value) => ({
    value,
    percent: (value / safeDuration) * 100,
    label: formatAxisTime(value),
  }));
}

function buildHundredMsLabeledTicks(durationMs) {
  const safeDuration = Math.max(1, Number(durationMs || 0));
  const ticks = [];
  for (let value = 100; value < safeDuration; value += 100) {
    if (value % 1000 === 0) continue;
    ticks.push({
      value,
      percent: (value / safeDuration) * 100,
      label: formatAxisTime(value),
    });
  }
  return ticks;
}

function buildRulerMinorTicks(durationMs) {
  const safeDuration = Math.max(1, Number(durationMs || 0));
  const step = safeDuration <= 10000 ? 100 : safeDuration <= 30000 ? 200 : 500;
  const ticks = [];
  for (let value = step; value < safeDuration; value += step) {
    if (value % 1000 === 0) continue;
    ticks.push({
      value,
      percent: (value / safeDuration) * 100,
    });
  }
  return ticks;
}

function shouldShowHundredMsLabels(ruler, durationMs) {
  if (!ruler || currentOverviewZoom() < 2.5 || durationMs <= 0) {
    return false;
  }
  const track = ruler.closest(".wave-track");
  const trackWidth = track?.getBoundingClientRect?.().width || 0;
  if (!trackWidth) {
    return false;
  }
  const pixelsPerHundredMs = trackWidth / (durationMs / 100);
  return pixelsPerHundredMs >= 56;
}

function overviewScaleDurationMs() {
  return Math.max(0, Number(app.overviewScaleDurationMs || app.modalData?.reference_duration_ms || 0));
}

function currentOverviewZoom() {
  return clamp(Number(dom.waveZoomInput?.value || Math.round(app.overviewZoom * 100) || 100) / 100, 1, 10);
}

function setOverviewZoom(zoom) {
  const normalized = clamp(Number(zoom || 1), 1, 10);
  app.overviewZoom = normalized;
  if (dom.waveZoomInput) {
    dom.waveZoomInput.value = String(Math.round(normalized * 100));
  }
  saveClientSettings();
  updateWaveZoomLabel();
  applyOverviewWaveformPresentation();
}

function adjustOverviewZoom(delta) {
  setOverviewZoom(currentOverviewZoom() + Number(delta || 0));
}

function updateWaveZoomLabel() {
  if (!dom.waveZoomLabel) return;
  const zoom = currentOverviewZoom();
  dom.waveZoomLabel.textContent = `${Math.round(zoom * 100)}%`;
}

function updateOverviewScaleBadge() {
  if (!dom.modalScaleBadge) return;
  const durationMs = overviewScaleDurationMs();
  dom.modalScaleBadge.classList.toggle("hidden", durationMs <= 0);
  if (durationMs > 0) {
    dom.modalScaleBadge.textContent = `统一时间尺 00:00.000 - ${formatAxisTime(durationMs)}`;
  }
}

function collectSilencePadding() {
  return {
    lead_ms: Math.max(0, Number(dom.silenceLeadInput?.value || 0)),
    tail_ms: Math.max(0, Number(dom.silenceTailInput?.value || 0)),
    insert_ms: Math.max(0, Number(dom.silenceInsertInput?.value || 0)),
  };
}

function updateSilenceLabels() {
  const padding = collectSilencePadding();
  const text = `补空白：前 ${padding.lead_ms} ms / 后 ${padding.tail_ms} ms / 中间 ${padding.insert_ms} ms`;
  document.querySelectorAll('[data-role="silence-label"]').forEach((node) => {
    node.textContent = text;
  });
}

function selectionModeText(kind) {
  if (kind === "trim") return "框选模式：删除/裁剪范围";
  if (kind === "insert") return "框选模式：段中插空点";
  return "框选模式：噪声样本";
}

function setOverviewSelectionMode(kind) {
  const normalized = kind === "trim" || kind === "insert" ? kind : "noise";
  app.overviewSelectionMode = normalized;
  updateOverviewSelectionControls();
  document.querySelectorAll(".wave-card").forEach((article) => {
    article.querySelector(".wave-canvas")?.__waveController?.setActiveKind(normalized);
  });
}

function updateOverviewSelectionControls() {
  if (!dom.modalSelectionModeLabel) return;
  const kind = app.overviewSelectionMode || "noise";
  dom.modalSelectionModeLabel.textContent = selectionModeText(kind);
  [
    [dom.modalNoiseModeBtn, "noise"],
    [dom.modalTrimModeBtn, "trim"],
    [dom.modalInsertModeBtn, "insert"],
  ].forEach(([button, buttonKind]) => {
    button?.classList.toggle("is-active", buttonKind === kind);
  });
}

function renderTimeRuler(ruler, durationMs) {
  if (!ruler) return;
  const safeDuration = Math.max(0, Number(durationMs || 0));
  if (safeDuration <= 0) {
    ruler.innerHTML = "";
    ruler.classList.add("hidden");
    return;
  }
  const ticks = buildRulerTicks(safeDuration);
  const detailedTicks = shouldShowHundredMsLabels(ruler, safeDuration) ? buildHundredMsLabeledTicks(safeDuration) : [];
  const minorTicks = detailedTicks.length ? [] : buildRulerMinorTicks(safeDuration);
  ruler.classList.remove("hidden");
  ruler.classList.toggle("is-detailed", detailedTicks.length > 0);
  ruler.innerHTML = `
    <div class="wave-ruler__inner">
      ${minorTicks
        .map(
          (tick) => `
            <span class="wave-ruler__tick wave-ruler__tick--minor" style="left:${tick.percent}%"></span>
          `
        )
        .join("")}
      ${detailedTicks
        .map(
          (tick) => `
            <span class="wave-ruler__tick wave-ruler__tick--detail" style="left:${tick.percent}%">
              <span class="wave-ruler__label">${escapeHtml(tick.label)}</span>
            </span>
          `
        )
        .join("")}
      ${ticks
        .map(
          (tick, index) => `
            <span class="wave-ruler__tick wave-ruler__tick--major ${index === 0 ? "is-start" : ""} ${index === ticks.length - 1 ? "is-end" : ""}" style="left:${tick.percent}%">
              <span class="wave-ruler__label">${escapeHtml(tick.label)}</span>
            </span>
          `
        )
        .join("")}
    </div>
  `;
}

function applyWaveformPresentation(article) {
  if (!article) return;
  const controller = article.querySelector(".wave-canvas")?.__waveController;
  const track = article.querySelector('[data-role="wave-track"]');
  const ruler = article.querySelector('[data-role="time-ruler"]');
  const scaleDurationMs = overviewScaleDurationMs();
  if (track) {
    track.style.width = `${currentOverviewZoom() * 100}%`;
  }
  renderTimeRuler(ruler, scaleDurationMs);
  if (controller) {
    controller.setReferenceDuration(scaleDurationMs);
    controller.resize();
  }
}

function applyOverviewWaveformPresentation() {
  updateWaveZoomLabel();
  updateOverviewScaleBadge();
  document.querySelectorAll(".wave-card").forEach((article) => applyWaveformPresentation(article));
}

class WaveformCanvas {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.options = options;
    this.surface = options.surface || canvas;
    this.noiseOverlay = options.noiseOverlay || null;
    this.trimOverlay = options.trimOverlay || null;
    this.insertOverlay = options.insertOverlay || null;
    this.points = [];
    this.durationMs = 0;
    this.referenceDurationMs = Math.max(0, Number(options.referenceDurationMs || 0));
    this.progressMs = 0;
    this.baseTrimRegion = normalizeRegion(options.trimRegion, 120);
    this.trimSelectionRegion = normalizeRegion(options.trimSelectionRegion || options.trimRegion, 120);
    this.noiseSelectionRegion = normalizeRegion(options.noiseSelectionRegion, 80);
    this.insertPointMs = normalizePoint(options.insertPointMs, this.durationMs);
    this.activeKind = ["noise", "trim", "insert"].includes(options.activeKind)
      ? options.activeKind
      : options.allowNoiseProfile
        ? "noise"
        : "trim";
    this.dragMode = "";
    this.anchorMs = 0;
    this.dragInitial = null;
    this.selecting = false;
    this.selectingKind = "";
    this.dpr = Math.max(1, window.devicePixelRatio || 1);
    this.resizeObserver = null;
    this.bindPointer();
    this.attachResizeObserver();
    this.resize();
  }

  setData(payload = {}) {
    const points = Array.isArray(payload.points) ? payload.points : [];
    const durationMs = Number(payload.durationMs ?? payload.duration_ms ?? 0);
    const trimRegion = payload.trimRegion ?? payload.trim_region ?? null;
    const trimSelectionRegion = payload.trimSelectionRegion ?? payload.trim_selection_region ?? null;
    const noiseSelectionRegion = payload.noiseSelectionRegion ?? payload.noise_selection_region ?? null;
    const insertPointMs = payload.insertPointMs ?? payload.insert_point_ms ?? null;

    this.points = points;
    this.durationMs = durationMs || 0;
    this.baseTrimRegion = normalizeRegion(trimRegion, 120);
    this.trimSelectionRegion = normalizeRegion(trimSelectionRegion ?? trimRegion, 120);
    this.noiseSelectionRegion = normalizeRegion(noiseSelectionRegion, 80);
    this.insertPointMs = normalizePoint(insertPointMs, this.durationMs);
    this.renderSelectionOverlays();
    this.draw();
  }

  setReferenceDuration(referenceDurationMs) {
    this.referenceDurationMs = Math.max(0, Number(referenceDurationMs || 0));
    this.renderSelectionOverlays();
    this.draw();
  }

  resize() {
    this.syncSurfaceSize();
    this.draw();
  }

  setProgress(progressMs) {
    this.progressMs = progressMs || 0;
    this.draw();
  }

  setActiveKind(kind) {
    if (kind === "noise" || kind === "trim" || kind === "insert") {
      this.activeKind = kind;
      this.draw();
    }
  }

  restoreTrimSelection() {
    this.trimSelectionRegion = normalizeRegion(this.baseTrimRegion, 120);
    this.emitTrimChange();
    this.renderSelectionOverlays();
    this.draw();
  }

  clearTrimSelection() {
    this.trimSelectionRegion = null;
    this.emitTrimChange();
    this.renderSelectionOverlays();
    this.draw();
  }

  clearNoiseSelection() {
    this.noiseSelectionRegion = null;
    this.emitNoiseChange();
    this.renderSelectionOverlays();
    this.draw();
  }

  currentTrimSelection() {
    return this.trimSelectionRegion;
  }

  currentNoiseSelection() {
    return this.noiseSelectionRegion;
  }

  currentInsertPoint() {
    return this.insertPointMs;
  }

  bindPointer() {
    this.surface.addEventListener("mousedown", (event) => this.onPointerDown(event));
    window.addEventListener("mousemove", (event) => this.onPointerMove(event));
    window.addEventListener("mouseup", (event) => this.onPointerUp(event));
    this.surface.addEventListener("dragstart", (event) => event.preventDefault());
    this.surface.addEventListener("contextmenu", (event) => event.preventDefault());
  }

  attachResizeObserver() {
    if (!("ResizeObserver" in window)) {
      return;
    }
    this.resizeObserver = new ResizeObserver(() => {
      this.resize();
    });
    this.resizeObserver.observe(this.surface);
  }

  syncSurfaceSize() {
    const rect = this.surface.getBoundingClientRect();
    const cssWidth = Math.max(1, Math.floor(rect.width));
    const cssHeight = Math.max(1, Math.floor(rect.height));
    const pixelWidth = Math.max(1, Math.floor(cssWidth * this.dpr));
    const pixelHeight = Math.max(1, Math.floor(cssHeight * this.dpr));
    if (this.canvas.width !== pixelWidth || this.canvas.height !== pixelHeight) {
      this.canvas.width = pixelWidth;
      this.canvas.height = pixelHeight;
    }
    this.ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
  }

  onPointerDown(event) {
    if (event.button !== 0) return;
    if (!this.durationMs || !this.points.length) return;
    event.preventDefault();
    event.stopPropagation();
    const ms = this.msFromClientX(event.clientX);
    if (this.options.allowInsertPoint && this.activeKind === "insert") {
      this.selecting = true;
      this.selectingKind = "insert";
      this.setInsertPoint(ms);
      return;
    }
    if (this.options.allowTrimDrag && this.activeKind === "trim" && this.trimSelectionRegion) {
      const hit = this.hitTrimHandle(event.clientX);
      if (hit) {
        this.dragMode = hit;
        this.anchorMs = ms;
        this.dragInitial = [...this.trimSelectionRegion];
        return;
      }
    }
    if (!this.options.allowNoiseProfile && !this.options.allowTrimEdit && !this.options.allowTrimSelection && !this.options.allowInsertPoint) return;
    this.selecting = true;
    this.anchorMs = ms;
    this.selectingKind = this.activeKind;
    this.surface.classList.add("is-selecting");
    this.setRegion(this.activeKind, [ms, ms], true);
  }

  onPointerMove(event) {
    if (!this.durationMs || !this.points.length) return;
    if (this.dragMode && this.dragInitial) {
      event.preventDefault();
      const currentMs = this.msFromClientX(event.clientX);
      const [start, end] = this.dragInitial;
      const minSpan = 120;
      if (this.dragMode === "start") {
        this.trimSelectionRegion = [Math.max(0, Math.min(currentMs, end - minSpan)), end];
      } else if (this.dragMode === "end") {
        this.trimSelectionRegion = [start, Math.min(this.durationMs, Math.max(currentMs, start + minSpan))];
      } else if (this.dragMode === "move") {
        const span = end - start;
        const delta = currentMs - this.anchorMs;
        const newStart = clamp(start + delta, 0, Math.max(0, this.durationMs - span));
        this.trimSelectionRegion = [newStart, newStart + span];
      }
      this.emitTrimChange();
      this.renderSelectionOverlays();
      this.draw();
      return;
    }
    if (!this.selecting) return;
    event.preventDefault();
    const currentMs = this.msFromClientX(event.clientX);
    if (this.selectingKind === "insert") {
      this.setInsertPoint(currentMs);
      return;
    }
    this.setRegion(this.selectingKind, [this.anchorMs, currentMs], true);
  }

  onPointerUp(event) {
    if (event) {
      event.preventDefault?.();
    }
    if (this.dragMode) {
      this.dragMode = "";
      this.dragInitial = null;
      this.surface.classList.remove("is-selecting");
      return;
    }
    if (!this.selecting) return;
    this.selecting = false;
    this.surface.classList.remove("is-selecting");
    if (this.selectingKind === "insert") {
      this.selectingKind = "";
      return;
    }
    this.setRegion(this.selectingKind, this.currentRegion(this.selectingKind), false);
    this.selectingKind = "";
  }

  setRegion(kind, region, temporary) {
    const normalized = normalizeRegion(region, kind === "noise" ? 80 : 120, this.durationMs, temporary);
    if (kind === "noise") {
      this.noiseSelectionRegion = normalized;
      this.emitNoiseChange();
    } else {
      this.trimSelectionRegion = normalized;
      this.emitTrimChange();
    }
    this.draw();
    this.renderSelectionOverlays();
  }

  currentRegion(kind) {
    return kind === "noise" ? this.noiseSelectionRegion : this.trimSelectionRegion;
  }

  setInsertPoint(pointMs) {
    this.insertPointMs = normalizePoint(pointMs, this.durationMs);
    this.emitInsertChange();
    this.draw();
    this.renderSelectionOverlays();
  }

  emitNoiseChange() {
    if (typeof this.options.onNoiseChange === "function") {
      this.options.onNoiseChange(this.noiseSelectionRegion);
    }
  }

  emitTrimChange() {
    if (typeof this.options.onTrimChange === "function") {
      this.options.onTrimChange(this.trimSelectionRegion);
    }
  }

  emitInsertChange() {
    if (typeof this.options.onInsertChange === "function") {
      this.options.onInsertChange(this.insertPointMs);
    }
  }

  msFromClientX(clientX) {
    const rect = this.waveRect();
    const ratio = clamp((clientX - rect.left) / Math.max(1, rect.width), 0, 1);
    const scaledMs = Math.round(ratio * this.displayDurationMs());
    return Math.round(clamp(scaledMs, 0, this.durationMs || this.displayDurationMs()));
  }

  pxFromMs(ms) {
    const rect = this.waveRect();
    const width = Math.max(1, rect.width);
    return (clamp(ms, 0, this.displayDurationMs()) / Math.max(1, this.displayDurationMs())) * width;
  }

  hitTrimHandle(clientX) {
    if (!this.trimSelectionRegion) return "";
    const rect = this.waveRect();
    const left = rect.left + this.pxFromMs(this.trimSelectionRegion[0]);
    const right = rect.left + this.pxFromMs(this.trimSelectionRegion[1]);
    if (Math.abs(clientX - left) <= 12) return "start";
    if (Math.abs(clientX - right) <= 12) return "end";
    if (clientX > left && clientX < right) return "move";
    return "";
  }

  draw() {
    this.syncSurfaceSize();
    const rect = this.canvas.getBoundingClientRect();
    const width = Math.max(1, rect.width);
    const height = Math.max(1, rect.height);
    const ctx = this.ctx;
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#f4f9ff";
    ctx.fillRect(0, 0, width, height);
    ctx.fillStyle = "#eaf3ff";
    ctx.fillRect(12, 12, width - 24, height - 24);

    if (!this.points.length) {
      ctx.fillStyle = "#7a868b";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.font = "14px Microsoft YaHei UI";
      ctx.fillText("波形加载中…", width / 2, height / 2);
      return;
    }

    const waveLeft = 12;
    const waveTop = 12;
    const waveWidth = width - 24;
    const waveHeight = height - 24;
    const centerY = waveTop + waveHeight / 2;
    const scaleDurationMs = this.displayDurationMs();
    const actualWaveWidth = Math.max(1, waveWidth * clamp(this.durationMs / Math.max(1, scaleDurationMs), 0, 1));

    ctx.strokeStyle = "#d3c5b2";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(waveLeft, centerY);
    ctx.lineTo(waveLeft + waveWidth, centerY);
    ctx.stroke();

    if (this.options.allowNoiseProfile && this.noiseSelectionRegion) {
      drawSelection(ctx, waveLeft, waveTop, waveWidth, waveHeight, scaleDurationMs, this.noiseSelectionRegion, {
        fill: "rgba(59, 106, 200, 0.12)",
        start: "#3b6ac8",
        end: "#5a8ae2",
      });
    }

    const trimRegionToDraw = this.options.allowTrimSelection || this.options.allowTrimEdit
      ? this.trimSelectionRegion
      : this.baseTrimRegion;
    if (trimRegionToDraw) {
      drawSelection(ctx, waveLeft, waveTop, waveWidth, waveHeight, scaleDurationMs, trimRegionToDraw, {
        fill: this.options.allowNoiseProfile ? "rgba(217, 117, 60, 0.14)" : "rgba(31, 111, 100, 0.12)",
        start: this.options.allowNoiseProfile ? "#d9753c" : "#d94343",
        end: this.options.allowNoiseProfile ? "#ef9e61" : "#2e62d6",
        handles: Boolean(this.options.allowTrimDrag || this.options.allowTrimEdit),
      });
    }

    if (this.options.allowInsertPoint && this.insertPointMs != null) {
      const insertX = waveLeft + waveWidth * clamp(this.insertPointMs / scaleDurationMs, 0, 1);
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(insertX, waveTop);
      ctx.lineTo(insertX, waveTop + waveHeight);
      ctx.stroke();
      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.arc(insertX, waveTop + 10, 4, 0, Math.PI * 2);
      ctx.fill();
    }

    ctx.strokeStyle = "#1f6f64";
    ctx.lineWidth = 1.15;
    const step = actualWaveWidth / Math.max(1, this.points.length - 1);
    this.points.forEach((value, index) => {
      const amplitude = Math.max(1, Math.min(1, Math.abs(value)) * waveHeight * 0.46);
      const x = waveLeft + index * step;
      ctx.beginPath();
      ctx.moveTo(x, centerY - amplitude);
      ctx.lineTo(x, centerY + amplitude);
      ctx.stroke();
    });

    if (this.durationMs > 0 && this.progressMs > 0) {
      const progressX = waveLeft + waveWidth * clamp(this.progressMs / scaleDurationMs, 0, 1);
      ctx.strokeStyle = "#b65032";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(progressX, waveTop);
      ctx.lineTo(progressX, waveTop + waveHeight);
      ctx.stroke();
    }
  }

  renderSelectionOverlays() {
    this.renderSingleOverlay(this.noiseOverlay, this.noiseSelectionRegion);
    this.renderSingleOverlay(this.trimOverlay, this.trimSelectionRegion);
    this.renderPointOverlay(this.insertOverlay, this.insertPointMs);
  }

  renderSingleOverlay(overlay, region) {
    if (!overlay) return;
    if (!region || !this.displayDurationMs()) {
      overlay.classList.add("hidden");
      return;
    }
    const displayDurationMs = this.displayDurationMs();
    const startPercent = clamp(region[0] / Math.max(1, displayDurationMs), 0, 1) * 100;
    const endPercent = clamp(region[1] / Math.max(1, displayDurationMs), 0, 1) * 100;
    overlay.classList.remove("hidden");
    overlay.style.left = `${startPercent}%`;
    overlay.style.width = `${Math.max(0.2, endPercent - startPercent)}%`;
  }

  renderPointOverlay(overlay, pointMs) {
    if (!overlay) return;
    if (pointMs == null || !this.displayDurationMs()) {
      overlay.classList.add("hidden");
      return;
    }
    const displayDurationMs = this.displayDurationMs();
    const positionPercent = clamp(pointMs / Math.max(1, displayDurationMs), 0, 1) * 100;
    overlay.classList.remove("hidden");
    overlay.style.left = `${positionPercent}%`;
  }

  displayDurationMs() {
    return Math.max(this.durationMs || 0, this.referenceDurationMs || 0, 1);
  }

  waveRect() {
    const rect = this.surface.getBoundingClientRect();
    return {
      left: rect.left + 12,
      top: rect.top + 12,
      width: Math.max(1, rect.width - 24),
      height: Math.max(1, rect.height - 24),
      right: rect.left + 12 + Math.max(1, rect.width - 24),
      bottom: rect.top + 12 + Math.max(1, rect.height - 24),
    };
  }
}

function normalizeRegion(region, minSpan = 80, durationMs = Infinity, allowZero = false) {
  if (!region || region.length < 2) return null;
  let start = Math.min(Number(region[0]), Number(region[1]));
  let end = Math.max(Number(region[0]), Number(region[1]));
  start = Math.max(0, Math.round(start));
  end = Math.max(0, Math.round(end));
  if (Number.isFinite(durationMs)) {
    end = Math.min(end, durationMs);
  }
  if (allowZero && start === end) return [start, end];
  if (end - start < minSpan) {
    if (Number.isFinite(durationMs)) {
      end = Math.min(durationMs, start + minSpan);
      start = Math.max(0, end - minSpan);
    } else {
      end = start + minSpan;
    }
  }
  return [start, end];
}

function normalizePoint(pointMs, durationMs = Infinity) {
  if (pointMs == null || pointMs === "") return null;
  let value = Math.round(Number(pointMs));
  if (!Number.isFinite(value)) return null;
  value = Math.max(0, value);
  if (Number.isFinite(durationMs)) {
    value = Math.min(value, Math.max(0, Math.round(durationMs)));
  }
  return value;
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function drawSelection(ctx, left, top, width, height, durationMs, region, colors) {
  const startX = left + width * (region[0] / Math.max(1, durationMs));
  const endX = left + width * (region[1] / Math.max(1, durationMs));
  ctx.fillStyle = colors.fill;
  ctx.fillRect(startX, top, Math.max(1, endX - startX), height);
  ctx.strokeStyle = colors.start;
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(startX, top);
  ctx.lineTo(startX, top + height);
  ctx.stroke();
  ctx.strokeStyle = colors.end;
  ctx.beginPath();
  ctx.moveTo(endX, top);
  ctx.lineTo(endX, top + height);
  ctx.stroke();
  if (colors.handles) {
    ctx.fillStyle = colors.start;
    ctx.beginPath();
    ctx.arc(startX, top + height / 2, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = colors.end;
    ctx.beginPath();
    ctx.arc(endX, top + height / 2, 5, 0, Math.PI * 2);
    ctx.fill();
  }
}

function updateGainFields() {
  if (!dom.gainModeSelect) return;
  const mode = dom.gainModeSelect.value || "loudnorm";
  dom.gainDbField.classList.toggle("hidden", mode !== "fixed");
  dom.gainPresetField.classList.toggle("hidden", mode !== "loudnorm");
  const dynamicMode = mode === "dynaudnorm";
  dom.gainIntensityField.classList.toggle("hidden", !dynamicMode);
  dom.gainPreserveField.classList.toggle("hidden", !dynamicMode);
}

function collectGainOptions() {
  return {
    mode: dom.gainModeSelect?.value || "loudnorm",
    gain_db: Number(dom.gainDbInput?.value || 6),
    loudness_preset: dom.gainPresetSelect?.value || "recommended",
    dynamic_intensity: dom.gainIntensitySelect?.value || "medium",
    preserve_dynamics: Boolean(dom.gainPreserveToggle?.checked),
  };
}

function gainModeText(mode) {
  if (mode === "fixed") return "普通增幅";
  if (mode === "dynaudnorm") return "均衡增幅";
  return "智能增幅";
}

function updateGainLabels() {
  const text = `当前增幅：${gainModeText(collectGainOptions().mode)}`;
  document.querySelectorAll('[data-role="gain-label"]').forEach((node) => {
    node.textContent = text;
  });
}

async function openOverview(mode) {
  try {
    app.modalMode = mode;
    dom.overviewModal.classList.remove("hidden");
    dom.modalTitle.textContent = "加载中…";
    dom.overviewList.innerHTML = "";
    await loadOverview(mode);
  } catch (error) {
    console.error(error);
    toast(String(error.message || error));
    closeOverviewModal();
  }
}

function stopCurrentOverviewAudio() {
  if (!app.currentAudio) return;
  app.currentAudio.pause();
  try {
    app.currentAudio.currentTime = 0;
  } catch (error) {
    console.warn("reset audio position failed", error);
  }
  app.currentAudio = null;
}

async function loadOverview(mode) {
  stopCurrentOverviewAudio();
  const response = await fetch(`/api/overview/${mode}`, { cache: "no-store" });
  const result = await response.json();
  if (!response.ok || result.ok === false) {
    throw new Error(result.error || `总览读取失败：${response.status}`);
  }
  app.modalData = result.data;
  renderOverview(result.data);
}

function compactOverviewNote(data) {
  if (data.mode === "converted") {
    return "顶部工具条可直接批量增幅、降噪和裁剪。";
  }
  if (data.mode === "trimmed") {
    return "向下滚动查看全部裁剪结果。";
  }
  if (data.mode === "source") {
    return "向下滚动查看全部原始波形。";
  }
  return data.note || "";
}

function buildNoiseBadgeText(profile) {
  if (!profile) {
    return "未选噪声样本";
  }
  const taskName = String(profile.task_name || "");
  const shortName = taskName.length > 12 ? `${taskName.slice(0, 12)}…` : taskName;
  return shortName
    ? `噪声样本 ${shortName} | ${profile.start_ms}-${profile.end_ms} ms`
    : `噪声样本 ${profile.start_ms}-${profile.end_ms} ms`;
}

function buildTrimSampleStatusText(status) {
  if (!status) {
    return "样本辅助：未加载";
  }
  const enabledText = status.enabled ? "已启用" : "未启用";
  return `样本辅助：${enabledText} | 正 ${Number(status.positive_count || 0)} / 负 ${Number(status.negative_count || 0)}`;
}

function trimSampleMessage(status) {
  return status?.message || "样本集仅对高精度人声模型生效。";
}

function renderTrimSampleGuidanceStatus(status, precision) {
  if (!dom.trimSampleGuidedStatus) return;
  const sampleStatus = status || {};
  const positive = Number(sampleStatus.positive_count || 0);
  const negative = Number(sampleStatus.negative_count || 0);
  const minPositive = Number(sampleStatus.min_positive || 10);
  const minNegative = Number(sampleStatus.min_negative || 10);
  const enabled = Boolean(sampleStatus.enabled);
  const configured = Boolean(sampleStatus.guided_config_enabled);
  const precisionText = precision === "high" ? "高精度" : "普通精度";
  const stateText = enabled
    ? "已参与高精度裁剪判断"
    : configured
      ? "已开启，待高精度模式和样本数量满足后生效"
      : "未开启，仅收集样本";
  dom.trimSampleGuidedStatus.textContent =
    `样本辅助判断：${stateText}。当前模型：${precisionText}；正样本 ${positive}/${minPositive}，负样本 ${negative}/${minNegative}。`;
}

function updateTrimSampleStatusInOverview(status) {
  if (!status) return;
  if (app.modalData) {
    app.modalData.trim_sample_status = status;
  }
  if (app.snapshot) {
    app.snapshot.trim_sample_status = status;
  }
  renderTrimSampleGuidanceStatus(status, app.snapshot?.trim_model_precision);
  document.querySelectorAll(".selection-pill--sample").forEach((node) => {
    node.textContent = buildTrimSampleStatusText(status);
  });
}

function renderOverview(data) {
  app.overviewScaleDurationMs = Number(data.reference_duration_ms || 0);
  dom.modalEyebrow.textContent = data.mode === "converted" ? "Converted Overview" : "Waveform Overview";
  dom.modalTitle.textContent = data.title;
  dom.modalNote.textContent = compactOverviewNote(data);
  dom.modalNote.classList.toggle("hidden", !dom.modalNote.textContent);
  if (app.overviewStandalone) {
    document.title = `${data.title} - 音频处理`;
    dom.closeModalBtn.textContent = "←";
    dom.closeModalBtn.setAttribute("aria-label", "返回主页面");
  } else {
    dom.closeModalBtn.textContent = "×";
    dom.closeModalBtn.setAttribute("aria-label", "关闭");
  }
  dom.modalCountBadge.textContent = `${data.count} 条波形`;
  dom.waveZoomInput.value = String(Math.round(currentOverviewZoom() * 100));
  const trimEnabled = data.items.some((item) => item.allow_manual_trim || item.allow_trim_selection);
  dom.modalBatchTrimBtn.classList.toggle("hidden", !trimEnabled);
  dom.modalBatchTrimBtn.disabled = !trimEnabled;
  const smartTrimPreviewEnabled = data.mode === "converted" && data.items.some((item) => item.allow_trim_selection);
  dom.modalPreviewSmartTrimBtn.classList.toggle("hidden", !smartTrimPreviewEnabled);
  dom.modalPreviewSmartTrimBtn.disabled = !smartTrimPreviewEnabled;

  const noiseEnabled = data.mode === "converted" && data.items.some((item) => item.allow_noise_profile);
  const gainEnabled = data.mode === "converted" && data.items.length > 0;
  const selectionModeEnabled = data.mode === "converted" && data.items.some((item) =>
    item.allow_noise_profile || item.allow_trim_selection
  );
  dom.modalSelectionModePanel.classList.toggle("hidden", !selectionModeEnabled);
  updateOverviewSelectionControls();
  dom.modalGainPanel.classList.toggle("hidden", !gainEnabled);
  dom.modalBatchGainBtn.classList.toggle("hidden", !gainEnabled);
  dom.modalBatchGainBtn.disabled = !gainEnabled;
  dom.modalBatchSmartNoiseBtn.classList.toggle("hidden", !noiseEnabled);
  dom.modalBatchSmartNoiseBtn.disabled = !noiseEnabled;
  dom.modalBatchNoiseBtn.classList.toggle("hidden", !noiseEnabled);
  dom.modalBatchNoiseBtn.disabled = !data.noise_profile;
  dom.modalNoiseBadge.classList.toggle("hidden", !noiseEnabled);
  dom.modalNoiseBadge.textContent = buildNoiseBadgeText(data.noise_profile);
  dom.modalPaddingPanel.classList.toggle("hidden", data.mode !== "converted");

  if (data.skipped?.length) {
    dom.modalSkipped.classList.remove("hidden");
    dom.modalSkipped.textContent = `以下任务未纳入总览：${data.skipped.slice(0, 5).join("；")}${data.skipped.length > 5 ? `；其余 ${data.skipped.length - 5} 条已省略` : ""}`;
  } else {
    dom.modalSkipped.classList.add("hidden");
    dom.modalSkipped.textContent = "";
  }

  updateGainFields();

  dom.overviewList.innerHTML = "";
  data.items.forEach((item) => {
    const card = buildWaveCard(item, data.mode);
    dom.overviewList.appendChild(card);
  });
  renderOverviewProcessingProgress(app.snapshot);
  updateSilenceLabels();
  requestAnimationFrame(() => applyOverviewWaveformPresentation());
}

function closeOverviewModal() {
  if (app.overviewStandalone) {
    window.close();
    if (!window.closed) {
      window.location.href = "/";
    }
    return;
  }
  dom.overviewModal.classList.add("hidden");
  stopCurrentOverviewAudio();
  app.modalMode = "";
  app.modalData = null;
}

function buildWaveCard(item, mode) {
  const article = document.createElement("article");
  article.className = "wave-card";
  article.dataset.taskId = item.task_id;

  const currentSourceChip = item.current_source_kind
    ? `<span class="chip">${escapeHtml(item.current_source_kind)}</span>`
    : "";

  article.innerHTML = `
    <div class="wave-card__head">
      <h3 class="wave-card__title">${item.index}. ${escapeHtml(item.task_name)}</h3>
      <div class="wave-card__chips">
        <span class="chip">格式：${escapeHtml(item.format_text)}</span>
        <span class="chip">时长：${formatDuration(item.duration_seconds)}</span>
        ${currentSourceChip}
      </div>
    </div>
    <div class="wave-path">${escapeHtml(item.display_path)}</div>
    <div class="wave-preview">
      <div class="wave-scroll">
        <div class="wave-track" data-role="wave-track">
          <div class="wave-canvas-wrap">
            <canvas class="wave-canvas"></canvas>
            <div class="wave-hit-area"></div>
          </div>
          <div class="wave-ruler hidden" data-role="time-ruler"></div>
        </div>
      </div>
    </div>
    <div class="wave-card__player">
      <div class="wave-card__transport">
        <button class="btn btn--primary btn--slim" data-action="play">播放</button>
        <button class="btn btn--ghost btn--slim" data-action="pause">暂停</button>
        <button class="btn btn--ghost btn--slim" data-action="replay">重听</button>
      </div>
      <div class="wave-card__timeline">
        <input class="audio-slider" data-role="slider" type="range" min="0" max="0" value="0">
        <span data-role="position">00:00 / 00:00</span>
      </div>
    </div>
    <div class="wave-extra"></div>
  `;

  const canvas = article.querySelector(".wave-canvas");
  const hitArea = article.querySelector(".wave-hit-area");
  const extra = article.querySelector(".wave-extra");
  const waveform = new WaveformCanvas(canvas, {
    surface: hitArea,
    referenceDurationMs: Number(item.duration_ms || app.overviewScaleDurationMs || 0),
    allowNoiseProfile: Boolean(item.allow_noise_profile),
    allowTrimSelection: Boolean(item.allow_trim_selection),
    allowTrimEdit: Boolean(item.allow_manual_trim),
    allowTrimDrag: Boolean(item.allow_trim_selection || item.allow_manual_trim),
    allowInsertPoint: mode === "converted",
    activeKind: mode === "converted" ? app.overviewSelectionMode : "trim",
    trimRegion: item.trim_region,
    trimSelectionRegion: item.trim_selection_region,
    noiseSelectionRegion: item.noise_selection_region,
    onNoiseChange: (region) => updateSelectionLabels(article, { noise: region }),
    onTrimChange: (region) => updateSelectionLabels(article, { trim: region }),
    onInsertChange: (point) => updateSelectionLabels(article, { insert: point }),
  });
  canvas.__waveController = waveform;

  setupAudioControls(article, item, mode, waveform);
  renderExtraControls(extra, article, item, mode, waveform);
  updateSelectionLabels(article, {
    trim: waveform.currentTrimSelection(),
    noise: waveform.currentNoiseSelection(),
    insert: waveform.currentInsertPoint(),
  });

  fetch(`/api/waveform/${item.task_id}?mode=${mode}`, { cache: "no-store" })
    .then((res) => res.json())
    .then((result) => {
      if (!result.ok) throw new Error(result.error || "波形读取失败");
      const data = result.data;
      waveform.resize();
      waveform.setData(data);
      updateSelectionLabels(article, {
        trim: waveform.currentTrimSelection(),
        noise: waveform.currentNoiseSelection(),
        insert: waveform.currentInsertPoint(),
      });
      const durationLabel = article.querySelector('[data-role="position"]');
      durationLabel.textContent = `00:00 / ${formatDuration(data.duration_ms / 1000)}`;
      article.dataset.audioVersion = data.audio_url_version;
    })
    .catch((error) => {
      console.error(error);
      toast(String(error.message || error));
    });

  return article;
}

function renderExtraControls(container, article, item, mode, waveform) {
  const reloadCurrentOverview = async () => {
    article.querySelectorAll("button, input, select").forEach((element) => {
      element.disabled = true;
    });
    app.overviewReloadPending = false;
    await loadOverview(app.modalMode);
  };

  if (mode === "source" && item.allow_manual_trim) {
    const sampleStatus = app.modalData?.trim_sample_status || app.snapshot?.trim_sample_status;
    const sampleControls = item.allow_trim_label
      ? `
        <div class="wave-card__sample-row">
          <span class="selection-pill selection-pill--sample">${escapeHtml(buildTrimSampleStatusText(sampleStatus))}</span>
          <div class="wave-card__sample-actions">
            <button class="btn btn--ghost btn--slim" data-action="save-trim-sample">保存样本</button>
            <button class="btn btn--ghost btn--slim" data-action="mark-no-speech">无有效人声</button>
          </div>
        </div>
      `
      : `<div class="wave-card__sample-row"><span class="selection-pill selection-pill--sample">${escapeHtml(trimSampleMessage(sampleStatus))}</span></div>`;
    container.innerHTML = `
      <p class="hint">原始总览会预置智能裁剪范围，你可以拖动边界或整体平移后再直接裁剪。</p>
      <div class="wave-card__selection">
        <span class="selection-pill selection-pill--trim" data-role="trim-label" data-label-kind="trim">裁剪范围：未生成</span>
        <button class="btn btn--ghost" data-action="restore-trim">恢复智能范围</button>
        <button class="btn btn--primary" data-action="apply-trim">按当前范围裁剪</button>
      </div>
      ${sampleControls}
    `;
    article.querySelector('[data-action="restore-trim"]').addEventListener("click", () => waveform.restoreTrimSelection());
    article.querySelector('[data-action="apply-trim"]').addEventListener("click", async () => {
      const region = waveform.currentTrimSelection();
      if (!region) return toast("请先选择一段裁剪范围。");
      const result = await callApi("/api/trim/current", {
        task_id: item.task_id,
        start_ms: region[0],
        end_ms: region[1],
      });
      if (result !== undefined) {
        await reloadCurrentOverview();
      }
    });
    article.querySelector('[data-action="save-trim-sample"]')?.addEventListener("click", async () => {
      const region = waveform.currentTrimSelection();
      if (!region) return toast("请先选择一段裁剪范围。");
      const result = await callApi("/api/trim-label/current", {
        task_id: item.task_id,
        start_ms: region[0],
        end_ms: region[1],
        label_source: "manual_confirmed",
        mode,
      });
      if (result !== undefined) {
        toast(`已保存样本：正 ${result.positive_saved || 0} / 负 ${result.negative_saved || 0}`);
        updateTrimSampleStatusInOverview(result);
      }
    });
    article.querySelector('[data-action="mark-no-speech"]')?.addEventListener("click", async () => {
      if (!window.confirm("确认将当前音频标记为无有效人声？")) return;
      const result = await callApi("/api/trim-label/no-speech", {
        task_id: item.task_id,
        label_source: "manual_confirmed",
        mode,
      });
      if (result !== undefined) {
        toast(`已保存负样本：${result.negative_saved || 0}`);
        updateTrimSampleStatusInOverview(result);
      }
    });
    return;
  }

  if (mode === "converted") {
    const padding = collectSilencePadding();
    const sampleStatus = app.modalData?.trim_sample_status || app.snapshot?.trim_sample_status;
    const sampleControls = item.allow_trim_label
      ? `
        <div class="wave-card__sample-row">
          <span class="selection-pill selection-pill--sample">${escapeHtml(buildTrimSampleStatusText(sampleStatus))}</span>
          <div class="wave-card__sample-actions">
            <button class="btn btn--ghost btn--slim" data-action="save-trim-sample">保存样本</button>
            <button class="btn btn--ghost btn--slim" data-action="mark-no-speech">无有效人声</button>
          </div>
        </div>
      `
      : `
        <div class="wave-card__sample-row">
          <span class="selection-pill selection-pill--sample">${escapeHtml(trimSampleMessage(sampleStatus))}</span>
        </div>
      `;
    container.innerHTML = `
      <div class="wave-extra__converted">
        <div class="wave-card__control-grid">
          <section class="wave-card__control-panel wave-card__control-panel--noise">
            <div class="wave-card__panel-row">
              <span class="selection-pill selection-pill--noise" data-role="noise-label">噪声样本：未选择</span>
              <div class="wave-card__panel-actions">
                <button class="btn btn--ghost btn--slim" data-action="clear-noise">清除噪声</button>
                <button class="btn btn--accent btn--slim" data-action="smart-noise-current">智能降噪</button>
                <button class="btn btn--primary btn--slim" data-action="noise-current">当前降噪</button>
                <button class="btn btn--primary btn--slim" data-action="noise-profile">提取特征</button>
              </div>
            </div>
          </section>
          <section class="wave-card__control-panel wave-card__control-panel--trim">
            <div class="wave-card__panel-row">
              <span class="selection-pill selection-pill--trim" data-role="trim-label" data-label-kind="segment">片段范围：未选择</span>
              <div class="wave-card__panel-actions">
                <button class="btn btn--ghost btn--slim" data-action="clear-trim">清除选区</button>
                <button class="btn btn--primary btn--slim" data-action="apply-trim">当前裁剪</button>
                <button class="btn btn--ghost btn--slim" data-action="delete-selection">删除选区</button>
              </div>
            </div>
            ${sampleControls}
          </section>
          <section class="wave-card__control-panel wave-card__control-panel--gain">
            <div class="wave-card__panel-row">
              <span class="selection-pill" data-role="gain-label">当前增幅：${escapeHtml(gainModeText(collectGainOptions().mode))}</span>
              <div class="wave-card__panel-actions">
                <button class="btn btn--accent btn--slim" data-action="gain-current">当前增幅</button>
              </div>
            </div>
          </section>
          <section class="wave-card__control-panel wave-card__control-panel--silence">
            <div class="wave-card__panel-meta">
              <span class="selection-pill" data-role="silence-label">补空白：前 ${padding.lead_ms} ms / 后 ${padding.tail_ms} ms</span>
            </div>
            <div class="wave-card__panel-row">
              <span class="selection-pill selection-pill--insert" data-role="insert-label">插入点：未选择</span>
              <div class="wave-card__panel-actions">
                <button class="btn btn--ghost btn--slim" data-action="pad-before">段前补空白</button>
                <button class="btn btn--ghost btn--slim" data-action="pad-after">段后补空白</button>
                <button class="btn btn--primary btn--slim" data-action="insert-silence">选点插空白</button>
              </div>
            </div>
          </section>
        </div>
      </div>
    `;
    article.querySelector('[data-action="clear-noise"]').addEventListener("click", () => waveform.clearNoiseSelection());
    article.querySelector('[data-action="clear-trim"]').addEventListener("click", () => waveform.clearTrimSelection());
    article.querySelector('[data-action="smart-noise-current"]').addEventListener("click", async () => {
      const result = await callApi("/api/noise-reduce/smart-current", { task_id: item.task_id });
      if (result !== undefined) {
        app.overviewReloadPending = true;
        toast("智能降噪已开始，完成后会刷新波形。");
      }
    });
    article.querySelector('[data-action="noise-profile"]').addEventListener("click", async () => {
      const region = waveform.currentNoiseSelection();
      if (!region) return toast("请先框选一段纯噪声区域。");
      await runOverviewCurrentOperation("噪声特征提取中", () =>
        callApi("/api/noise-profile", { task_id: item.task_id, start_ms: region[0], end_ms: region[1] })
      );
    });
    article.querySelector('[data-action="noise-current"]').addEventListener("click", async () => {
      const region = waveform.currentNoiseSelection();
      if (!region) return toast("请先框选一段纯噪声区域。");
      const result = await callApi("/api/noise-reduce/current", { task_id: item.task_id, start_ms: region[0], end_ms: region[1] });
      if (result !== undefined) {
        await reloadCurrentOverview();
      }
    });
    article.querySelector('[data-action="apply-trim"]').addEventListener("click", async () => {
      const region = waveform.currentTrimSelection();
      if (!region) return toast("请先框选一段裁剪范围。");
      await runOverviewCurrentOperation("当前裁剪中", () =>
        callApi("/api/trim/current", { task_id: item.task_id, start_ms: region[0], end_ms: region[1] })
      );
    });
    article.querySelector('[data-action="save-trim-sample"]')?.addEventListener("click", async () => {
      const region = waveform.currentTrimSelection();
      if (!region) return toast("请先框选一段裁剪范围。");
      const result = await callApi("/api/trim-label/current", {
        task_id: item.task_id,
        start_ms: region[0],
        end_ms: region[1],
        label_source: "manual_confirmed",
        mode,
      });
      if (result !== undefined) {
        toast(`已保存样本：正 ${result.positive_saved || 0} / 负 ${result.negative_saved || 0}`);
        updateTrimSampleStatusInOverview(result);
      }
    });
    article.querySelector('[data-action="mark-no-speech"]')?.addEventListener("click", async () => {
      if (!window.confirm("确认将当前音频标记为无有效人声？")) return;
      const result = await callApi("/api/trim-label/no-speech", {
        task_id: item.task_id,
        label_source: "manual_confirmed",
        mode,
      });
      if (result !== undefined) {
        toast(`已保存负样本：${result.negative_saved || 0}`);
        updateTrimSampleStatusInOverview(result);
      }
    });
    article.querySelector('[data-action="delete-selection"]').addEventListener("click", async () => {
      const region = waveform.currentTrimSelection();
      if (!region) return toast("请先框选要删除的音频片段。");
      await runOverviewCurrentOperation("删除选区中", () =>
        callApi("/api/delete-segment/current", {
          task_id: item.task_id,
          start_ms: region[0],
          end_ms: region[1],
        })
      );
    });
    article.querySelector('[data-action="gain-current"]').addEventListener("click", async () => {
      updateGainLabels();
      const result = await callApi("/api/gain/current", {
        task_id: item.task_id,
        options: collectGainOptions(),
      });
      if (result !== undefined) {
        await reloadCurrentOverview();
      }
    });
    article.querySelector('[data-action="pad-before"]').addEventListener("click", async () => {
      const padding = collectSilencePadding();
      if (padding.lead_ms <= 0) {
        return toast("请先把段前空白设置为大于 0 ms。");
      }
      await runOverviewCurrentOperation("段前补空白中", () =>
        callApi("/api/silence/current", {
          task_id: item.task_id,
          before_ms: padding.lead_ms,
          after_ms: 0,
        })
      );
    });
    article.querySelector('[data-action="pad-after"]').addEventListener("click", async () => {
      const padding = collectSilencePadding();
      if (padding.tail_ms <= 0) {
        return toast("请先把段后空白设置为大于 0 ms。");
      }
      await runOverviewCurrentOperation("段后补空白中", () =>
        callApi("/api/silence/current", {
          task_id: item.task_id,
          before_ms: 0,
          after_ms: padding.tail_ms,
        })
      );
    });
    article.querySelector('[data-action="insert-silence"]').addEventListener("click", async () => {
      const padding = collectSilencePadding();
      const point = waveform.currentInsertPoint();
      if (point == null) {
        return toast("请先在波形中点选一个插入空白的位置。");
      }
      if (padding.insert_ms <= 0) {
        return toast("请先把段中空白设置为大于 0 ms。");
      }
      await runOverviewCurrentOperation("选点插空白中", () =>
        callApi("/api/silence/insert-current", {
          task_id: item.task_id,
          position_ms: point,
          duration_ms: padding.insert_ms,
        })
      );
    });
    return;
  }

  container.innerHTML = `<p class="hint">裁剪后总览用于集中复核结果和试听，不再叠加额外选区。</p>`;
}

function setupAudioControls(article, item, mode, waveform) {
  const playBtn = article.querySelector('[data-action="play"]');
  const pauseBtn = article.querySelector('[data-action="pause"]');
  const replayBtn = article.querySelector('[data-action="replay"]');
  const slider = article.querySelector('[data-role="slider"]');
  const positionLabel = article.querySelector('[data-role="position"]');
  const audio = new Audio();
  audio.preload = "auto";
  let isDraggingSlider = false;
  let loadedVersion = "";

  const fallbackDurationMs = Math.max(0, Math.floor(Number(item.duration_seconds || 0) * 1000));
  slider.max = String(fallbackDurationMs);
  slider.value = "0";

  const ensureAudioSource = () => {
    const version = String(article.dataset.audioVersion || "0");
    if (audio.src && loadedVersion === version) {
      return;
    }
    audio.pause();
    audio.currentTime = 0;
    audio.src = `/api/audio/${item.task_id}?mode=${mode}&v=${version}`;
    loadedVersion = version;
  };

  const renderPosition = (positionMs, durationMs) => {
    const safeDurationMs = Math.max(0, Number(durationMs || 0));
    const safePositionMs = Math.max(0, Math.min(Number(positionMs || 0), safeDurationMs || Number(positionMs || 0)));
    slider.max = String(safeDurationMs > 0 ? Math.floor(safeDurationMs) : fallbackDurationMs);
    slider.value = String(Math.floor(safePositionMs));
    waveform.setProgress(Math.floor(safePositionMs));
    positionLabel.textContent = `${formatDuration(safePositionMs / 1000)} / ${formatDuration(safeDurationMs / 1000)}`;
  };

  const refreshPosition = () => {
    const durationMs = Number.isFinite(audio.duration) ? Math.floor(audio.duration * 1000) : fallbackDurationMs;
    renderPosition(Math.floor(audio.currentTime * 1000), durationMs);
  };

  playBtn.addEventListener("click", async () => {
    if (app.currentAudio && app.currentAudio !== audio) {
      app.currentAudio.pause();
      app.currentAudio.currentTime = 0;
    }
    app.currentAudio = audio;
    ensureAudioSource();
    try {
      await audio.play();
    } catch (error) {
      console.error(error);
      toast("当前音频无法播放，请稍后重试。");
    }
  });
  pauseBtn.addEventListener("click", () => audio.pause());
  replayBtn.addEventListener("click", async () => {
    ensureAudioSource();
    audio.currentTime = 0;
    try {
      await audio.play();
    } catch (error) {
      console.error(error);
    }
  });

  const applySliderSeek = () => {
    const nextMs = Math.max(0, Number(slider.value || 0));
    const durationMs = Number.isFinite(audio.duration) ? Math.floor(audio.duration * 1000) : fallbackDurationMs;
    if (durationMs > 0) {
      audio.currentTime = Math.min(nextMs, durationMs) / 1000;
    }
    renderPosition(nextMs, durationMs);
  };

  slider.addEventListener("pointerdown", () => {
    isDraggingSlider = true;
  });
  slider.addEventListener("pointerup", () => {
    isDraggingSlider = false;
    applySliderSeek();
  });
  slider.addEventListener("input", () => {
    applySliderSeek();
  });
  slider.addEventListener("change", () => {
    isDraggingSlider = false;
    applySliderSeek();
  });
  audio.addEventListener("timeupdate", () => {
    if (!isDraggingSlider) {
      refreshPosition();
    }
  });
  audio.addEventListener("loadedmetadata", refreshPosition);
  audio.addEventListener("seeking", refreshPosition);
  audio.addEventListener("seeked", refreshPosition);
  audio.addEventListener("pause", refreshPosition);
  audio.addEventListener("ended", refreshPosition);
}

function updateSelectionLabels(article, payload) {
  const trimLabel = article.querySelector('[data-role="trim-label"]');
  const noiseLabel = article.querySelector('[data-role="noise-label"]');
  const insertLabel = article.querySelector('[data-role="insert-label"]');

  if ("trim" in payload && trimLabel) {
    const trimLabelKind = trimLabel.dataset.labelKind || "trim";
    trimLabel.textContent = payload.trim
      ? `${trimLabelKind === "segment" ? "片段范围" : "裁剪范围"}：${formatAxisTime(payload.trim[0])} - ${formatAxisTime(payload.trim[1])}`
      : trimLabelKind === "segment"
        ? "片段范围：未选择"
        : "裁剪范围：未生成";
  }

  if ("noise" in payload && noiseLabel) {
    noiseLabel.textContent = payload.noise
      ? `噪声样本：${formatAxisTime(payload.noise[0])} - ${formatAxisTime(payload.noise[1])}`
      : "噪声样本：未选择";
  }

  if ("insert" in payload && insertLabel) {
    insertLabel.textContent = payload.insert != null
      ? `插入点：${formatAxisTime(payload.insert)}`
      : "插入点：未选择";
  }
}

function collectBatchTrimPayload() {
  return [...dom.overviewList.querySelectorAll(".wave-card")]
    .map((card) => {
      const controller = card.querySelector(".wave-canvas")?.__waveController;
      const region = controller?.currentTrimSelection?.();
      if (!region) return null;
      return {
        task_id: card.dataset.taskId,
        start_ms: region[0],
        end_ms: region[1],
      };
    })
    .filter(Boolean);
}
