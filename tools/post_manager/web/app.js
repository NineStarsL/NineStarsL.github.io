"use strict";

(() => {
  const $ = (selector) => document.querySelector(selector);
  const ui = {
    create: $("#create-dialog"), form: $("#create-form"), createError: $("#create-error"),
    styles: document.querySelectorAll("[data-style]"), theme: $("#theme-button"),
    refresh: $("#refresh-button"), undo: $("#undo-button"), batch: $("#batch-info"),
    notice: $("#notice"), noticeText: $("#notice-text"), noticeRefresh: $("#notice-refresh"),
    search: $("#search-input"), from: $("#date-from"), to: $("#date-to"),
    tag: $("#tag-filter"), status: $("#status-filter"), reset: $("#reset-filters"),
    selectedCount: $("#selected-count"), clear: $("#clear-selection"), all: $("#select-all"),
    body: $("#posts-body"), table: $("#table-container"), filteredCount: $("#filtered-count"),
    summary: $("#table-summary"), load: $("#load-status"), bulk: $("#bulk-toolbar"),
    weight: $("#bulk-weight"), tags: $("#bulk-tags"), groups: $("#duplicate-groups"),
    dialog: $("#preview-dialog"), dialogTitle: $("#dialog-title"), dialogDescription: $("#dialog-description"),
    dialogError: $("#dialog-error"), dialogErrorText: $("#dialog-error-text"),
    preview: $("#preview-changes"), confirm: $("#apply-button"), cancel: $("#cancel-preview"),
    footnote: $("#dialog-footnote"), dialogRefresh: $("#dialog-refresh")
  };
  const token = $("meta[name='post-manager-token']")?.content || "";
  const state = {
    posts: [], filtered: [], selected: new Set(), lastBatch: null, canUndo: false,
    loading: false, busy: false, stale: true, request: 0, pending: null
  };

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = String(text);
    return element;
  }

  function notice(kind, message, retry = false) {
    ui.notice.className = `notice ${kind}`;
    ui.noticeText.textContent = message;
    ui.notice.hidden = false;
    ui.noticeRefresh.hidden = !retry;
  }

  async function request(path, body) {
    const options = { headers: { Accept: "application/json" }, cache: "no-store", credentials: "same-origin" };
    if (body !== undefined) {
      if (!token || token === "__POST_MANAGER_TOKEN__") throw new Error("页面验证信息缺失，请通过本地管理服务重新打开此页面。");
      options.method = "POST";
      options.headers["Content-Type"] = "application/json";
      options.headers["X-Post-Manager-Token"] = token;
      options.body = JSON.stringify(body);
    }
    let response;
    try { response = await fetch(path, options); }
    catch { throw new Error("无法连接本地管理服务，请确认服务仍在运行后重试。"); }
    let data;
    try { data = await response.json(); }
    catch { throw new Error("本地服务返回了无法读取的响应，请刷新后重试。"); }
    if (!response.ok) {
      const message = typeof data.error === "string" ? data.error : `操作未完成（${response.status}）`;
      if (path === "/api/create") {
        if (response.status === 409) throw new Error(`${message}，请更换日期。`);
        if (response.status === 400) throw new Error(`请检查日期和随笔内容。${message}`);
      }
      throw new Error(response.status === 409 ? `${message} 请刷新列表后重新选择。` : message);
    }
    return data;
  }

  function safeLink(label, url, className = "") {
    let parsed;
    try { parsed = new URL(url, window.location.href); } catch { return node("span", className, label); }
    if (!url || !["http:", "https:"].includes(parsed.protocol)) return node("span", className, label);
    const link = node("a", className, label);
    link.href = parsed.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.title = "在新标签页打开 Hugo 预览";
    return link;
  }

  function dateOnly(value) { return String(value || "").slice(0, 10); }
  function dateLabel(value) { return dateOnly(value) || "未设置日期"; }
  function validWeight(value) { return Number.isSafeInteger(value) && value > 0; }
  function prettyTime(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value || "") : date.toLocaleString("zh-CN", { hour12: false });
  }

  const statuses = { published: "已发布", draft: "已隐藏", scheduled: "待发布", expired: "已过期" };

  function renderTheme(dark) {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    ui.theme.textContent = dark ? "☀ 浅色" : "☾ 深色";
    ui.theme.title = dark ? "切换工作台到浅色模式" : "切换工作台到深色模式";
  }

  function renderStyle(style) {
    ui.styles.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.style === style)));
  }

  async function saveStyle(button) {
    if (button.getAttribute("aria-pressed") === "true" || state.busy) return;
    setBusy(true);
    try {
      const { siteStyle } = await request("/api/site-style", { style: button.dataset.style });
      renderStyle(siteStyle);
      refreshGit();
      notice("success", `前台默认风格已保存为「${button.textContent}」。`);
    } catch (error) {
      notice("error", `风格保存失败。${error.message}`, true);
    } finally { setBusy(false); }
  }

  const git = {
    dialog: $("#git-dialog"), form: $("#git-form"), submit: $("#git-submit"),
    push: $("#git-push"), message: $("#git-message"), output: $("#git-output"),
    close: $("#git-close"), cancel: $("#git-cancel"), summary: $("#git-summary"),
    files: $("#git-files"), count: $("#git-count"),
    progressWrap: $("#git-progress-wrap"), stage: $("#git-stage"),
    percent: $("#git-percent"), track: $("#git-progress-track"),
    bar: $("#git-progress-bar"), detail: $("#git-detail"), log: $("#git-log"),
    status: null, sequence: 0, polling: false, pollTimer: null
  };

  function renderGitProgress(job) {
    if (!job || (!job.running && !job.done)) {
      git.progressWrap.hidden = true;
      git.cancel.hidden = true;
      return;
    }
    git.progressWrap.hidden = false;
    const pct = Math.max(0, Math.min(100, Number(job.percent) || 0));
    git.stage.textContent = job.stage || (job.running ? "正在执行 Git 操作…" : "完成");
    git.percent.textContent = `${pct}%`;
    git.track.setAttribute("aria-valuenow", String(pct));
    git.bar.style.width = `${pct}%`;
    git.bar.classList.toggle("is-running", Boolean(job.running));
    git.bar.classList.toggle("is-error", Boolean(job.done && !job.ok));
    git.detail.textContent = job.detail || "";
    const logs = Array.isArray(job.logs) ? job.logs : [];
    if (logs.length) {
      git.log.hidden = false;
      git.log.textContent = logs.join("\n");
      git.log.scrollTop = git.log.scrollHeight;
    } else {
      git.log.hidden = true;
      git.log.textContent = "";
    }
    git.cancel.hidden = !job.running;
    git.cancel.disabled = Boolean(job.cancelled);
  }

  function updateGitControls() {
    const dirty = Boolean(git.status?.dirtyCount);
    const canPush = Boolean(git.status?.ahead);
    const busy = state.busy || git.polling;
    git.submit.disabled = busy || !(dirty || (canPush && git.push.checked));
    git.submit.textContent = !dirty && canPush ? "推送已有提交" : git.push.checked ? "提交并推送" : "仅提交";
    git.message.disabled = busy || !dirty;
    git.push.disabled = busy;
    git.close.disabled = false;
  }

  async function pollGitPublish() {
    if (git.polling) return;
    git.polling = true;
    setBusy(true);
    updateGitControls();
    try {
      while (true) {
        const job = await request("/api/git/publish/status");
        renderGitProgress(job);
        if (!job.running) {
          if (job.ok) {
            git.output.classList.remove("error");
            git.output.textContent = job.output || "已完成。";
            git.message.value = "";
          } else if (job.error) {
            git.output.classList.add("error");
            git.output.textContent = job.error;
          }
          break;
        }
        await new Promise(resolve => { git.pollTimer = setTimeout(resolve, 350); });
      }
    } catch (error) {
      git.output.classList.add("error");
      git.output.textContent = error.message;
    } finally {
      git.polling = false;
      clearTimeout(git.pollTimer);
      await refreshGit();
      setBusy(false);
      updateGitControls();
    }
  }

  async function refreshGit() {
    const sequence = ++git.sequence;
    git.status = null;
    git.summary.textContent = "正在读取 Git 状态…";
    git.files.replaceChildren();
    updateGitControls();
    try {
      const data = await request("/api/git/status");
      if (sequence !== git.sequence) return;
      if (!data.available) throw new Error(data.error || "Git 不可用。");
      git.status = data;
      git.count.textContent = data.dirtyCount + (data.ahead ? `↑${data.ahead}` : "");
      git.summary.textContent = `分支 ${data.branch} · ${data.dirtyCount} 个文件有变更 · ${data.ahead} 个提交待推送`;
      const list = document.createDocumentFragment();
      for (const file of data.files) list.append(node("li", "", `${file.status}  ${file.path}`));
      git.files.replaceChildren(list);
    } catch (error) {
      if (sequence !== git.sequence) return;
      git.count.textContent = "—";
      git.summary.textContent = error.message;
    }
    updateGitControls();
  }

  $("#git-button").addEventListener("click", async () => {
    git.output.textContent = "";
    git.output.classList.remove("error");
    refreshGit();
    git.dialog.showModal();
    try {
      const job = await request("/api/git/publish/status");
      if (job.running) {
        renderGitProgress(job);
        pollGitPublish();
      } else {
        renderGitProgress(null);
      }
    } catch {}
  });
  git.close.addEventListener("click", () => git.dialog.close());
  git.cancel.addEventListener("click", async () => {
    git.cancel.disabled = true;
    try {
      const job = await request("/api/git/publish/cancel", {});
      renderGitProgress(job);
    } catch (error) {
      git.output.classList.add("error");
      git.output.textContent = error.message;
    }
  });
  git.push.addEventListener("change", updateGitControls);
  git.form.addEventListener("submit", async event => {
    event.preventDefault();
    if (state.busy || git.polling || git.submit.disabled) return;
    git.output.classList.remove("error");
    git.output.textContent = "";
    try {
      const initial = await request("/api/git/publish/start", { message: git.message.value, push: git.push.checked });
      renderGitProgress(initial);
      pollGitPublish();
    } catch (error) {
      git.output.classList.add("error");
      git.output.textContent = error.message;
    }
  });

  function openCreate() {
    ui.form.reset();
    const today = new Date();
    today.setMinutes(today.getMinutes() - today.getTimezoneOffset());
    ui.form.elements.date.value = today.toISOString().slice(0, 10);
    ui.createError.hidden = true;
    ui.create.showModal();
  }

  function parseTags(input) {
    return [...new Set(input.split(/[,，;；\n]+/).map(tag => tag.trim()).filter(Boolean))];
  }

  async function createPost(event) {
    event.preventDefault();
    if (state.busy || state.loading || state.stale) return;
    const fields = Object.fromEntries(new FormData(ui.form));
    fields.title = fields.title.trim();
    fields.tags = parseTags(fields.tags);
    fields.draft = ui.form.elements.draft.checked;
    ui.createError.hidden = true;
    setBusy(true);
    for (const control of ui.form.elements) control.disabled = true;
    try {
      const { id, post } = await request("/api/create", fields);
      ui.create.close();
      await loadPosts(`已创建随笔「${post?.title || id}」。`);
    } catch (error) {
      ui.createError.textContent = error.message;
      ui.createError.hidden = false;
    } finally {
      for (const control of ui.form.elements) control.disabled = false;
      setBusy(false);
    }
  }

  function cover(url) {
    const frame = node("span", "cover");
    if (!url) return frame;
    let src;
    try { src = new URL(url, location.href); } catch { return frame; }
    if (src.origin !== location.origin || !["http:", "https:"].includes(src.protocol)) return frame;
    const image = node("img");
    image.alt = "";
    image.loading = "lazy";
    image.addEventListener("error", () => image.remove());
    image.src = src.href;
    frame.append(image);
    return frame;
  }

  function updateControls() {
    const blocked = state.loading || state.busy || state.stale;
    document.querySelectorAll(".mutation-control").forEach((element) => {
      element.disabled = blocked || (element.dataset.needsSelection === "true" && !state.selected.size);
    });
    ui.refresh.disabled = state.loading || state.busy;
    ui.noticeRefresh.disabled = state.loading || state.busy;
    ui.undo.disabled = blocked || !state.canUndo || !state.lastBatch;
    ui.all.disabled = blocked || !state.filtered.length;
    ui.clear.disabled = !state.selected.size || state.busy;
    ui.cancel.disabled = state.busy;
    ui.dialogRefresh.disabled = state.busy;
    ui.confirm.disabled = state.busy || !state.pending || state.pending.count === 0;
    [ui.search, ui.from, ui.to, ui.tag, ui.status, ui.reset].forEach((element) => { element.disabled = state.loading || state.busy; });
    ui.table.setAttribute("aria-busy", String(state.loading || state.busy));
    ui.selectedCount.textContent = String(state.selected.size);
    const selectedVisible = state.filtered.filter((post) => state.selected.has(post.id)).length;
    ui.all.checked = state.filtered.length > 0 && selectedVisible === state.filtered.length;
    ui.all.indeterminate = selectedVisible > 0 && selectedVisible < state.filtered.length;
    if (state.lastBatch) ui.batch.textContent = `最近批次：${state.lastBatch.count} 篇 · ${prettyTime(state.lastBatch.createdAt)}`;
    else ui.batch.textContent = "暂无可撤销的批次";
  }

  function setBusy(busy, message = "") {
    state.busy = busy;
    ui.load.classList.toggle("loading", busy);
    if (message) ui.load.textContent = message;
    updateControls();
  }

  function updateSelection() {
    ui.body.querySelectorAll("tr[data-id]").forEach((row) => {
      const selected = state.selected.has(row.dataset.id);
      row.classList.toggle("selected", selected);
      row.querySelector("input[type='checkbox']").checked = selected;
    });
    updateControls();
  }

  function tableCell(row, className = "", text) {
    const cell = node("td", className, text);
    row.append(cell);
    return cell;
  }

  function renderTable() {
    const fragment = document.createDocumentFragment();
    for (const post of state.filtered) {
      const row = node("tr", state.selected.has(post.id) ? "selected" : "");
      row.dataset.id = post.id;
      const checkbox = node("input", "mutation-control");
      checkbox.type = "checkbox";
      checkbox.checked = state.selected.has(post.id);
      checkbox.setAttribute("aria-label", `选择文章：${post.title}`);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) state.selected.add(post.id); else state.selected.delete(post.id);
        updateSelection();
      });
      tableCell(row, "checkbox-cell").append(checkbox);
      const time = node("time", "", dateLabel(post.date));
      if (post.date) time.dateTime = post.date;
      tableCell(row, "date-cell").append(time);
      const title = node("div", "title-wrap");
      const info = node("div", "post-info");
      const meta = node("div", "post-meta", `${post.wordCount ?? 0} 字`);
      if (post.healthIssues?.length) meta.append(node("span", "issue-badge", `体检 ${post.healthIssues.length}`));
      info.append(safeLink(post.title, post.previewUrl, "post-title"), meta);
      info.title = post.id;
      title.append(cover(post.coverThumbUrl), info);
      tableCell(row).append(title);
      const badge = node("span", `state-badge is-${post.publishStatus}`, statuses[post.publishStatus]);
      tableCell(row).append(badge);
      const tagList = node("div", "tag-list");
      if (post.tags.length) post.tags.forEach((tag) => tagList.append(node("span", "tag", tag)));
      else tagList.append(node("span", "empty-value", "—"));
      tableCell(row).append(tagList);
      const pin = node("button", "button compact secondary pin-button mutation-control", post.pinned ? "已置顶" : "置顶");
      pin.type = "button";
      pin.setAttribute("aria-pressed", String(post.pinned));
      pin.setAttribute("aria-label", `${post.pinned ? "取消置顶" : "置顶"}：${post.title}`);
      pin.dataset.rowAction = "pin";
      pin.addEventListener("click", () => preview([post.id], { pinned: !post.pinned }));
      tableCell(row).append(pin);
      const weightEditor = node("div", "weight-editor");
      const weight = node("input", "mutation-control");
      weight.type = "number";
      weight.min = "1";
      weight.step = "1";
      weight.placeholder = "留空";
      weight.value = post.weight === null ? "" : String(post.weight);
      weight.setAttribute("aria-label", `排序值：${post.title}`);
      weight.dataset.rowWeight = "true";
      const save = node("button", "text-button mutation-control", "保存");
      save.type = "button";
      save.dataset.rowAction = "weight";
      save.setAttribute("aria-label", `保存排序值：${post.title}`);
      const saveWeight = () => {
        const value = weight.value.trim() === "" ? null : Number(weight.value);
        if (weight.validity.badInput || (value !== null && !validWeight(value))) { notice("error", "排序值需为大于 0 的整数；留空可恢复按日期排列。"); weight.focus(); return; }
        preview([post.id], { weight: value });
      };
      save.addEventListener("click", saveWeight);
      weight.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); saveWeight(); } });
      weightEditor.append(weight, save);
      tableCell(row).append(weightEditor);
      const songCell = tableCell(row);
      for (const song of post.songs) {
        songCell.append(node("div", "song-title", song.title || (song.id ? `歌曲 #${song.id}` : "未命名歌曲")));
        songCell.append(node("div", "song-artist", song.artist || (song.id ? `ID ${song.id}` : "")));
      }
      if (!post.songs.length) songCell.append(node("span", "empty-value", "—"));
      fragment.append(row);
    }
    if (!state.filtered.length) {
      const row = node("tr");
      const cell = tableCell(row, "empty-cell", state.posts.length ? "没有符合筛选条件的文章，可调整筛选后再试。" : "暂无可管理的文章。");
      cell.colSpan = 8;
      fragment.append(row);
    }
    ui.body.replaceChildren(fragment);
    ui.filteredCount.textContent = String(state.filtered.length);
    ui.summary.textContent = `当前显示 ${state.filtered.length} / ${state.posts.length} 篇文章`;
    updateControls();
  }

  function filterPosts() {
    const search = ui.search.value.trim().toLocaleLowerCase("zh-CN");
    state.filtered = state.posts.filter((post) => {
      const date = dateOnly(post.date);
      return (!search || post.title.toLocaleLowerCase("zh-CN").includes(search))
        && (!ui.from.value || date >= ui.from.value)
        && (!ui.to.value || (date && date <= ui.to.value))
        && (!ui.tag.value || post.tags.includes(ui.tag.value))
        && (ui.status.value === "all" || ui.status.value === post.publishStatus);
    });
    const visible = new Set(state.filtered.map((post) => post.id));
    for (const id of state.selected) if (!visible.has(id)) state.selected.delete(id);
    renderTable();
  }

  function duplicateGroups() {
    const groups = new Map();
    state.posts.forEach((post) => {
      const seen = new Set();
      for (const song of post.songs) {
        const id = String(song.id ?? "");
        if (!id || seen.has(id)) continue;
        seen.add(id);
        if (!groups.has(id)) groups.set(id, []);
        groups.get(id).push({ post, song });
      }
    });
    return [...groups.entries()].filter(([, posts]) => posts.length > 1).sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
  }

  function renderDuplicates(groups) {
    const fragment = document.createDocumentFragment();
    for (const [id, entries] of groups) {
      const details = node("details", "song-group");
      details.dataset.songId = id;
      const summary = node("summary");
      const label = node("span");
      const song = entries.find(entry => entry.song.title)?.song || entries[0].song;
      label.append(node("span", "song-group-title", song.title || `歌曲 #${id}`), node("span", "song-group-meta", `${song.artist ? `${song.artist} · ` : ""}ID ${id}`));
      summary.append(label, node("span", "song-group-count", `${entries.length} 篇文章 ⌄`));
      const list = node("ul", "song-post-list");
      entries.forEach(({ post }) => {
        const item = node("li");
        const time = node("time", "", dateLabel(post.date));
        if (post.date) time.dateTime = post.date;
        item.append(safeLink(post.title, post.previewUrl), time);
        list.append(item);
      });
      details.append(summary, list);
      fragment.append(details);
    }
    if (!groups.length) fragment.append(node("p", "muted small", "没有重复使用的歌曲。"));
    ui.groups.replaceChildren(fragment);
    $("#duplicates-count").textContent = String(groups.length);
    $("#stat-duplicates").textContent = String(groups.length);
  }

  function issueText(issue) {
    const { type, path, actual, duplicateOf } = issue;
    switch (type) {
      case "brokenImage": return `图片无法加载 · ${path}`;
      case "caseMismatch": return `大小写不匹配 · 期望路径 ${path}，实际路径 ${actual}`;
      case "duplicateImage": return `重复图片 · ${path} 与 ${duplicateOf} 相同`;
      case "missingCover": return path ? `找不到封面 · ${path}` : "未设置封面";
      case "missingDescription": return "缺少摘要";
      default: return type;
    }
  }

  function renderHealth(health = {}) {
    const labels = {
      brokenImages: "裂图", caseMismatches: "大小写不匹配",
      duplicateImages: "重复图片", missingCovers: "缺失封面", missingDescriptions: "缺少摘要"
    };
    $("#stat-health").textContent = $("#health-count").textContent = health.totalIssues ?? 0;
    $("#health-counts").replaceChildren(...Object.entries(labels).map(([key, label]) =>
      node("span", health[key] ? "issue-badge" : "tag", `${label} ${health[key] ?? 0}`)));
    const grouped = new Map();
    for (const issue of health.items || []) {
      if (!grouped.has(issue.postId)) grouped.set(issue.postId, []);
      grouped.get(issue.postId).push(issue);
    }
    const fragment = document.createDocumentFragment();
    for (const post of state.posts) {
      const issues = grouped.get(post.id) || post.healthIssues;
      if (!issues?.length) continue;
      const group = node("article", "health-group");
      const list = node("ul");
      for (const issue of issues) list.append(node("li", "", issueText(issue)));
      group.append(safeLink(post.title, post.previewUrl), node("span", "muted", dateLabel(post.date)), list);
      fragment.append(group);
    }
    if (!fragment.childElementCount) fragment.append(node("p", "muted small", "本次体检未发现问题。"));
    $("#health-groups").replaceChildren(fragment);
  }

  function renderErrors(errors) {
    const container = $("#source-errors");
    const list = $("#source-error-list");
    container.hidden = !errors.length;
    $("#source-error-summary").textContent = `${errors.length} 条文章读取提示`;
    list.replaceChildren(...errors.map((error) => node("li", "", typeof error === "string" ? error : [error.path || error.id, error.error || error.message].filter(Boolean).join("：") || JSON.stringify(error))));
  }

  async function loadPosts(successMessage = "") {
    const sequence = ++state.request;
    state.loading = true;
    ui.load.classList.add("loading");
    ui.load.textContent = "正在读取文章…";
    updateControls();
    try {
      const data = await request("/api/posts");
      if (sequence !== state.request) return;
      if (!Array.isArray(data.posts)) throw new Error("文章列表格式异常，请检查本地服务后重新读取。");
      state.posts = data.posts.map((post) => ({
        ...post, id: String(post.id), title: String(post.title || "未命名文章"),
        date: String(post.date || ""), draft: Boolean(post.draft), pinned: Boolean(post.pinned),
        weight: validWeight(post.weight) ? post.weight : null,
        tags: Array.isArray(post.tags) ? post.tags.map(String) : [],
        songs: Array.isArray(post.songs) ? post.songs : (post.song ? [post.song] : []),
        publishStatus: Object.hasOwn(statuses, post.publishStatus) ? post.publishStatus : (post.draft ? "draft" : "published")
      }));
      state.lastBatch = data.lastBatch || null;
      state.canUndo = data.canUndo === undefined ? Boolean(state.lastBatch) : Boolean(data.canUndo);
      state.stale = false;
      const currentIds = new Set(state.posts.map((post) => post.id));
      for (const id of state.selected) if (!currentIds.has(id)) state.selected.delete(id);
      const oldTag = ui.tag.value;
      const tags = [...new Set([...(Array.isArray(data.tags) ? data.tags.map(String) : []), ...state.posts.flatMap((post) => post.tags)])].sort((a, b) => a.localeCompare(b, "zh-CN"));
      ui.tag.replaceChildren(node("option", "", "全部标签"));
      ui.tag.firstChild.value = "";
      tags.forEach((tag) => { const option = node("option", "", tag); option.value = tag; ui.tag.append(option); });
      ui.tag.value = tags.includes(oldTag) ? oldTag : "";
      $("#stat-total").textContent = String(state.posts.length);
      $("#stat-visible").textContent = String(state.posts.filter(post => post.publishStatus === "published").length);
      $("#stat-hidden").textContent = String(state.posts.filter(post => post.publishStatus === "draft").length);
      renderStyle(data.siteStyle);
      renderHealth(data.health);
      refreshGit();
      renderDuplicates(duplicateGroups());
      renderErrors(Array.isArray(data.errors) ? data.errors : []);
      filterPosts();
      ui.load.textContent = `已读取 ${state.posts.length} 篇 · ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
      if (successMessage) notice("success", successMessage); else ui.notice.hidden = true;
    } catch (error) {
      if (sequence !== state.request) return;
      state.stale = true;
      ui.load.textContent = "读取失败，请刷新重试";
      notice("error", `${successMessage ? `${successMessage} 但列表刷新失败。` : ""}${error.message} 刷新成功后可继续操作。`, true);
      if (!state.posts.length) {
        const row = node("tr");
        const cell = tableCell(row, "empty-cell", "未能读取文章，请点击上方“重新读取”。");
        cell.colSpan = 8;
        ui.body.replaceChildren(row);
      }
    } finally {
      if (sequence === state.request) { state.loading = false; ui.load.classList.remove("loading"); updateControls(); }
    }
  }

  function payload(ids, changes) {
    const revisions = {};
    ids.forEach((id) => { const post = state.posts.find((entry) => entry.id === id); if (post) Object.defineProperty(revisions, id, { value: post.revision, enumerable: true }); });
    return { ids: [...ids], revisions, changes };
  }

  function changeValue(field, value) {
    if (field === "draft") return value ? "隐藏" : "显示";
    if (field === "pinned") return value ? "置顶" : "未置顶";
    if (field === "weight") return value === null || value === undefined ? "按日期" : String(value);
    return Array.isArray(value) && value.length ? value.join("、") : "无标签";
  }

  function renderPreview(data) {
    const fields = { draft: "显示", pinned: "置顶", weight: "排序", tags: "标签" };
    const fragment = document.createDocumentFragment();
    for (const change of Array.isArray(data.changes) ? data.changes : []) {
      const item = node("article", "preview-item");
      item.append(node("h3", "", change.title || change.id));
      for (const [field, label] of Object.entries(fields)) {
        const before = change.before?.[field];
        const after = change.after?.[field];
        if (JSON.stringify(before) === JSON.stringify(after)) continue;
        const detail = node("p", "change-detail");
        detail.append(node("span", "change-field", label), node("span", "change-before", changeValue(field, before)), node("span", "change-arrow", "→"), node("span", "change-after", changeValue(field, after)));
        item.append(detail);
      }
      fragment.append(item);
    }
    if (!data.count) fragment.append(node("p", "muted small", "这些文章已是目标状态，没有需要更新的内容。"));
    ui.preview.replaceChildren(fragment);
  }

  async function preview(ids, changes) {
    if (state.busy || state.loading || state.stale || !ids.length) return;
    const body = payload(ids, changes);
    setBusy(true, "正在生成变更预览…");
    try {
      const data = await request("/api/preview", body);
      if (!Number.isInteger(data.count) || !Array.isArray(data.changes)) throw new Error("变更预览格式异常，请刷新列表后重试。");
      state.pending = { type: "apply", body, count: data.count };
      ui.dialogTitle.textContent = "确认变更";
      ui.dialogDescription.textContent = `将更新 ${data.count} 篇文章。请核对下方内容，确认后再应用。`;
      ui.footnote.textContent = "确认后将写入文章文件，并记录可撤销批次。";
      ui.confirm.textContent = "应用变更";
      ui.dialogError.hidden = true;
      renderPreview(data);
      ui.dialog.showModal();
    } catch (error) { notice("error", error.message, true); }
    finally { setBusy(false, state.pending ? "预览就绪" : "预览未完成"); }
  }

  function previewUndo() {
    if (state.busy || state.loading || state.stale || !state.lastBatch || !state.canUndo) return;
    state.pending = { type: "undo", batchId: state.lastBatch.id, count: state.lastBatch.count };
    ui.dialogTitle.textContent = "撤销最近批次";
    ui.dialogDescription.textContent = `将恢复最近批次涉及的 ${state.lastBatch.count} 篇文章。`;
    ui.footnote.textContent = "只有最新批次可以撤销。";
    ui.confirm.textContent = "确认撤销";
    ui.dialogError.hidden = true;
    ui.preview.replaceChildren(node("p", "muted small", `批次时间：${prettyTime(state.lastBatch.createdAt)}`), node("p", "muted small", `批次编号：${state.lastBatch.id}`));
    ui.dialog.showModal();
    updateControls();
  }

  async function confirmOperation() {
    const pending = state.pending;
    if (!pending || state.busy || !pending.count) return;
    setBusy(true, pending.type === "undo" ? "正在撤销批次…" : "正在应用变更…");
    ui.dialogError.hidden = true;
    try {
      let message;
      if (pending.type === "undo") {
        const result = await request("/api/undo", { batch_id: pending.batchId });
        message = `已恢复 ${result.restored} 篇文章。`;
        state.lastBatch = null;
        state.canUndo = false;
      } else {
        const result = await request("/api/apply", pending.body);
        message = `已更新 ${result.updated} 篇文章。`;
        state.lastBatch = result.batch || null;
        state.canUndo = Boolean(state.lastBatch);
      }
      state.pending = null;
      state.selected.clear();
      state.stale = true;
      ui.dialog.close();
      await loadPosts(message);
    } catch (error) {
      ui.dialogErrorText.textContent = error.message;
      ui.dialogError.hidden = false;
      ui.load.textContent = "操作未完成，文章列表已保留";
    } finally { setBusy(false); }
  }

  function bulkAction(action) {
    const ids = [...state.selected];
    if (!ids.length) return;
    const changes = { show: { draft: false }, hide: { draft: true }, pin: { pinned: true }, unpin: { pinned: false }, "clear-weight": { weight: null } };
    if (action === "weight") {
      const weight = Number(ui.weight.value);
      if (!validWeight(weight)) { notice("error", "请输入大于 0 的整数作为排序值。"); ui.weight.focus(); return; }
      preview(ids, { weight });
    } else if (action === "add-tags" || action === "remove-tags") {
      const tags = parseTags(ui.tags.value);
      if (!tags.length) { notice("error", "请先输入需要添加或移除的标签，多个标签用逗号分隔。"); ui.tags.focus(); return; }
      preview(ids, { [action === "add-tags" ? "add_tags" : "remove_tags"]: tags });
    } else if (changes[action]) preview(ids, changes[action]);
  }

  [ui.search, ui.from, ui.to].forEach((input) => input.addEventListener("input", filterPosts));
  [ui.tag, ui.status].forEach((select) => select.addEventListener("change", filterPosts));
  ui.reset.addEventListener("click", () => { ui.search.value = ""; ui.from.value = ""; ui.to.value = ""; ui.tag.value = ""; ui.status.value = "all"; filterPosts(); });
  ui.all.addEventListener("change", () => { state.filtered.forEach((post) => { if (ui.all.checked) state.selected.add(post.id); else state.selected.delete(post.id); }); updateSelection(); });
  ui.clear.addEventListener("click", () => { state.selected.clear(); updateSelection(); });
  ui.bulk.addEventListener("click", (event) => { const button = event.target.closest("button[data-bulk]"); if (button && !button.disabled) bulkAction(button.dataset.bulk); });
  ui.refresh.addEventListener("click", () => loadPosts());
  ui.noticeRefresh.addEventListener("click", () => loadPosts());
  ui.undo.addEventListener("click", previewUndo);
  ui.cancel.addEventListener("click", () => ui.dialog.close());
  ui.dialog.addEventListener("cancel", (event) => { if (state.busy) event.preventDefault(); });
  ui.dialog.addEventListener("close", () => { state.pending = null; updateControls(); });
  ui.confirm.addEventListener("click", confirmOperation);
  ui.dialogRefresh.addEventListener("click", () => { ui.dialog.close(); loadPosts(); });

  try { renderTheme(localStorage.getItem("post-manager-theme") === "dark"); }
  catch { renderTheme(false); }
  ui.theme.addEventListener("click", () => {
    renderTheme(document.documentElement.dataset.theme !== "dark");
    try { localStorage.setItem("post-manager-theme", document.documentElement.dataset.theme); }
    catch { notice("info", "浏览器未允许存储，主题仅在本页生效。"); }
  });
  ui.styles.forEach(button => button.addEventListener("click", () => saveStyle(button)));
  $("#create-button").addEventListener("click", openCreate);
  $("#cancel-create").addEventListener("click", () => ui.create.close());
  ui.create.addEventListener("cancel", event => { if (state.busy) event.preventDefault(); });
  ui.form.addEventListener("submit", createPost);
  document.querySelectorAll("button.stat-card").forEach(button => {
    button.addEventListener("click", () => {
      const panel = document.getElementById(button.getAttribute("aria-controls"));
      panel.open = true;
      panel.querySelector("summary").focus({ preventScroll: true });
      panel.scrollIntoView({ block: "start" });
    });
  });
  loadPosts();
})();
