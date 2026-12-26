/* MediaIndex dashboard — vanilla JS, no external dependencies. */
(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const CATEGORY_ORDER = ['subject', 'scene', 'composition', 'lighting_color', 'style', 'mood', 'usage'];
  const STATUS_LABEL = { done: '已识别', pending: '待识别', processing: '识别中', failed: '失败', missing: '已失效' };
  const VIEW_META = {
    overview: { eyebrow: 'DASHBOARD', title: '总览' },
    library: { eyebrow: 'LIBRARY', title: '素材库' },
    sources: { eyebrow: 'SCOPE', title: '来源与范围' },
    settings: { eyebrow: 'PARAMETERS', title: '参数与模型' },
    ai: { eyebrow: 'AI ACCESS', title: '给 AI 调用' },
  };

  const state = {
    overview: null,
    view: 'overview',
    loadingOverview: false,
    errorCount: 0,
    settingsDirty: false,
    metaRendered: false,
    sourceSelectSig: '',
    libSig: '',
    currentJobKey: '',
    sourceDialogId: null,
    modalAsset: null,
    library: {
      items: [], total: 0, status: 'done', source: '', q: '', limit: 24, offset: 0,
      loading: false, pendingReload: false,
    },
  };

  // ------------------------------------------------------------ tiny helpers
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
  const icon = (name, cls = '') => `<svg class="icon ${cls}"><use href="#i-${name}"/></svg>`;
  const nfmt = (n) => Number(n || 0).toLocaleString('zh-CN');
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function fmtBytes(n) {
    if (n === null || n === undefined) return '—';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(1)} MB`;
    return `${(n / 1024 ** 3).toFixed(2)} GB`;
  }

  function fmtTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
  }

  function fmtClock(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    return d.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function relTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    const diff = (Date.now() - d.getTime()) / 1000;
    if (diff < 45) return '刚刚';
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    return fmtTime(iso);
  }

  function flattenTags(analysis, usageFirst = true) {
    if (!analysis || !analysis.tags) return [];
    const order = usageFirst
      ? ['usage', 'subject', 'scene', 'composition', 'style', 'lighting_color', 'mood']
      : CATEGORY_ORDER;
    const out = [];
    for (const cat of order) {
      for (const name of (analysis.tags[cat] || [])) out.push({ name, cat });
    }
    return out;
  }

  function shortGpu(name) {
    return String(name || 'GPU').replace(/^NVIDIA\s+GeForce\s+/i, '').replace(/^NVIDIA\s+/i, '');
  }

  async function api(path, opts = {}) {
    const init = { method: opts.method || 'GET', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, init);
    let data = null;
    try { data = await res.json(); } catch (err) { /* ignore */ }
    if (!res.ok || (data && data.ok === false)) {
      throw new Error((data && data.error) || `请求失败（HTTP ${res.status}）`);
    }
    return data;
  }

  function toast(message, type = 'info') {
    const host = $('#toasts');
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = message;
    host.appendChild(el);
    setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 350); }, 3600);
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (err) { /* fall through */ }
    try {
      const ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px';
      document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
      return true;
    } catch (err) { return false; }
  }

  function debounce(fn, wait) {
    let t = null;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), wait); };
  }

  // ------------------------------------------------------------ navigation
  function switchView(name, updateHash = true) {
    if (!VIEW_META[name]) name = 'overview';
    state.view = name;
    $$('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === name));
    $$('.view').forEach((v) => v.classList.toggle('active', v.id === `view-${name}`));
    $('#page-eyebrow').textContent = VIEW_META[name].eyebrow;
    $('#page-title').textContent = VIEW_META[name].title;
    if (updateHash) history.replaceState(null, '', `#${name}`);
    $('.content').scrollTop = 0;
    if (name === 'library') { state.libSig = sigFromOverview() ; loadLibrary(true); }
    if (name === 'settings') populateSettings();
    if (name === 'sources') renderSources();
    if (name === 'ai') renderAI();
  }

  function sigFromOverview() {
    const d = state.overview;
    if (!d) return '';
    const s = d.stats;
    return [s.total, s.done, s.pending, s.processing, s.failed, s.missing,
      (d.sources || []).map((x) => `${x.id}:${x.name}:${x.enabled}:${x.path}:${x.last_scan_at}`).join('|')].join('/');
  }

  // ------------------------------------------------------------ overview
  let rendered = false;

  async function refreshOverview() {
    if (state.loadingOverview) return;
    state.loadingOverview = true;
    try {
      const data = await api('/api/overview');
      state.overview = data;
      state.loadingOverview = false;
      state.errorCount = 0;
      $('#conn-banner').classList.add('hidden');
      renderAll(data);
    } catch (err) {
      state.loadingOverview = false;
      state.errorCount += 1;
      $('#conn-banner').classList.remove('hidden');
      if (state.errorCount === 1) toast(`本地服务暂时不可用：${err.message}`, 'error');
    }
  }

  function renderAll(d) {
    renderChrome(d);
    renderOverview(d);
    renderSources();
    renderMeta(d);
    if (!state.settingsDirty) populateSettings();
    else updateSettingsModelStatus();
    updateSettingsButtons(d);
    renderAI();
    if (state.view === 'library') {
      const sig = sigFromOverview();
      if (sig !== state.libSig) { state.libSig = sig; loadLibrary(true); }
    }
  }

  function renderChrome(d) {
    const s = d.stats, w = d.worker;
    $('#side-port').textContent = d.app.port;
    let cls = 'idle', label = '空闲';
    if (w.paused) { cls = 'paused'; label = w.busy ? '当前张完成后暂停' : '已暂停'; }
    else if (w.busy) { cls = 'busy'; label = '识别中'; }
    else if ((s.pending + s.processing) > 0) { cls = 'busy'; label = '排队中'; }
    $('#worker-dot').className = `dot ${cls}`;
    $('#worker-label').textContent = label;
    $('#side-worker-dot').className = `dot ${cls}`;
    $('#side-worker-text').textContent = label;
    $('#side-model').textContent = d.settings.model;
    const g = d.gpu;
    $('#side-gpu').textContent = g.available
      ? `${shortGpu(g.name)} · ${((g.vram_free_mb || 0) / 1024).toFixed(1)} GB 显存可用`
      : 'GPU 状态不可用';

    const btn = $('#top-worker-btn');
    let action = 'none', text = '队列空闲', ic = 'check';
    if (w.paused) { action = 'start'; text = '继续识别'; ic = 'play'; }
    else if (w.busy) { action = 'pause'; text = '暂停'; ic = 'pause'; }
    else if (s.pending > 0) { action = 'start'; text = '开始识别'; ic = 'play'; }
    btn.dataset.action = action;
    btn.disabled = action === 'none';
    $('#top-worker-text').textContent = text;
    btn.querySelector('use').setAttribute('href', `#i-${ic}`);
  }

  function renderOverview(d) {
    const s = d.stats, w = d.worker, settings = d.settings;
    $('#hero-data-dir').textContent = d.app.data_dir;
    $('#stat-done').textContent = nfmt(s.done);
    $('#stat-done-sub').textContent = s.done ? `已写入特征库 · ${fmtBytes(s.bytes_done)}` : '等待第一张识别完成';
    const queueN = (s.pending || 0) + (s.processing || 0);
    $('#stat-queue').textContent = nfmt(queueN);
    $('#stat-q-dot').className = 'tiny-dot' + (s.processing > 0 ? ' busy' : '');
    $('#stat-queue-sub').textContent = s.processing > 0 ? '1 张识别中' : (queueN > 0 ? '等待本地模型处理' : '队列为空');
    $('#stat-failed').textContent = nfmt(s.failed);
    $('#stat-failed-sub').textContent = s.failed ? '可在参数页重试失败项' : '没有失败任务';
    $('#stat-total').textContent = nfmt(s.total);
    const enabledN = (d.sources || []).filter((x) => x.enabled).length;
    $('#stat-total-sub').textContent = `${(d.sources || []).length} 个来源 · ${enabledN} 个启用`;

    // hero feature = latest analyzed asset
    const feature = $('#hero-feature');
    const latest = (d.recent && d.recent[0]) || null;
    if (latest && latest.status === 'done') {
      const usage = ((latest.analysis || {}).tags || {}).usage || [];
      feature.innerHTML = `
        <figure data-feature-id="${latest.id}" title="点击查看完整特征">
          <img src="${esc(latest.thumb_url)}" alt="" loading="lazy">
          <div class="feature-overlay">
            <div class="feature-kicker"><span class="pulse-dot"></span>${esc(usage.slice(0, 2).join(' · ') || '已写入特征库')}</div>
            <div class="feature-copy">${esc(latest.caption || latest.filename)}</div>
          </div>
        </figure>`;
      const fig = feature.querySelector('figure');
      if (fig) fig.addEventListener('click', () => openAsset(Number(fig.dataset.featureId)));
    } else {
      feature.innerHTML = `<div class="hero-feature-empty">${icon('eye', 'big')}<div>等待第一张被识别的画面</div></div>`;
    }

    // progress
    const denom = Math.max(0, (s.total || 0) - (s.missing || 0));
    const pct = denom > 0 ? Math.round((s.done / denom) * 100) : 0;
    $('#progress-fill').style.width = `${clamp(pct, 0, 100)}%`;
    $('#progress-text').textContent = `${s.done} / ${denom || 0} 张已识别`;
    $('#progress-pct').textContent = `${pct}%`;
    let note = '';
    if (d.scan && d.scan.running) note = '正在扫描文件夹…';
    else if (!settings.auto_process) note = '新素材自动分析已关闭';
    else if (settings.auto_rescan_minutes > 0) note = `自动分析 · 每 ${settings.auto_rescan_minutes} 分钟增量扫描`;
    else note = '新素材自动分析已开启';
    $('#queue-auto-note').textContent = note;

    const qTitle = $('#queue-current-title'), qSub = $('#queue-current-sub'), qThumb = $('#queue-thumb');
    if (w.busy && w.current) {
      const started = w.current.started_at ? new Date(w.current.started_at).getTime() : Date.now();
      const el = Math.max(0, Math.floor((Date.now() - started) / 1000));
      qTitle.textContent = w.current.filename;
      qSub.textContent = `本地模型识别中 · 已用 ${el} 秒 · 完成后自动写入特征库`;
      const key = `job-${w.current.id}-${w.current.started_at}`;
      if (state.currentJobKey !== key) {
        state.currentJobKey = key;
        qThumb.innerHTML = `<div class="spinner"></div>`;
        const img = new Image();
        img.onload = () => { if (state.currentJobKey === key) { qThumb.innerHTML = ''; qThumb.appendChild(img); } };
        img.src = `/api/assets/${w.current.id}/thumb?t=${Date.now()}`;
      }
    } else {
      state.currentJobKey = '';
      qThumb.innerHTML = '';
      if (w.paused) {
        qTitle.textContent = '识别队列已暂停';
        qSub.textContent = '当前不再领取新任务。点击右上角「继续识别」恢复。';
      } else if (queueN > 0) {
        qTitle.textContent = settings.auto_process ? '等待本地模型接手…' : `${queueN} 张素材等待识别`;
        qSub.textContent = settings.auto_process ? '队列已就绪，马上开始分析。' : '新素材自动分析已关闭，点击右上角「开始识别」启动队列。';
      } else if (s.done > 0) {
        qTitle.textContent = '队列空闲';
        qSub.textContent = '全部素材已识别并写入特征库。AI 现在可以查询它们。';
      } else {
        qTitle.textContent = '还没有素材';
        qSub.textContent = '在「来源与范围」里确认文件夹，或点击「扫描全部来源」。';
      }
    }

    // device
    const g = d.gpu || {}, sys = d.system || {};
    $('#gpu-name').textContent = g.available ? g.name : 'GPU 不可用';
    $('#gpu-util').textContent = g.available ? `GPU ${g.utilization ?? '—'}% · ${Math.round(g.temperature_c ?? 0)}°C` : '';
    const vramPct = g.available && g.vram_total_mb ? (g.vram_used_mb / g.vram_total_mb) * 100 : 0;
    $('#vram-fill').style.width = `${clamp(vramPct, 0, 100)}%`;
    $('#vram-text').textContent = g.available
      ? `${(g.vram_used_mb / 1024).toFixed(1)} / ${(g.vram_total_mb / 1024).toFixed(1)} GB 已用`
      : '—';
    $('#ram-fill').style.width = `${clamp(sys.ram_percent || 0, 0, 100)}%`;
    $('#ram-text').textContent = sys.ram_total_gb ? `${sys.ram_used_gb} / ${sys.ram_total_gb} GB 已用 · CPU ${sys.cpu_percent ?? '—'}%` : '—';
    $('#device-model').textContent = settings.model;
    $('#ollama-version').textContent = d.ollama.version ? `v${d.ollama.version}` : (d.ollama.ok ? '已连接' : '未连接');
    const pill = $('#ollama-status');
    const pillText = $('#ollama-status-text');
    pill.classList.remove('ok', 'warn', 'err');
    const dot = pill.querySelector('.dot');
    dot.className = 'dot';
    if (!d.ollama.ok) { pill.classList.add('err'); dot.classList.add('error'); pillText.textContent = 'Ollama 未连接'; }
    else if (!d.ollama.model_ready) { pill.classList.add('warn'); dot.classList.add('paused'); pillText.textContent = '模型未安装'; }
    else { pill.classList.add('ok'); dot.classList.add('ok'); pillText.textContent = '模型就绪'; }

    $('#flow-scan').textContent = d.scan && d.scan.running
      ? '正在扫描文件夹…'
      : `${(d.sources || []).length} 个来源 · ${enabledN} 个启用 · 仅图片`;
    $('#flow-model').textContent = `${settings.model}${g.available ? ' · ' + shortGpu(g.name) : ''}`;

    renderRecent(d.recent || []);
    renderEvents(d.recent_events || []);
    updateTabCounts(d);

    // library source selector
    const sig = (d.sources || []).map((x) => `${x.id}:${x.name}:${x.enabled}`).join('|');
    if (sig !== state.sourceSelectSig) {
      state.sourceSelectSig = sig;
      const sel = $('#lib-source');
      sel.innerHTML = `<option value="">全部来源</option>` + (d.sources || []).map((x) =>
        `<option value="${x.id}">${esc(x.name)}${x.enabled ? '' : '（停用）'}</option>`).join('');
      if (state.library.source && !(d.sources || []).some((x) => String(x.id) === state.library.source)) {
        state.library.source = '';
      }
      sel.value = state.library.source;
    }
  }

  function renderRecent(items) {
    const host = $('#recent-strip');
    if (!items.length) {
      host.innerHTML = `<div class="recent-empty">识别完成的素材会出现在这里。</div>`;
      return;
    }
    host.innerHTML = items.map((a) => {
      const usage = (((a.analysis || {}).tags || {}).usage || []);
      return `
        <article class="recent-item" data-recent-id="${a.id}">
          <div class="recent-thumb">
            <img src="${esc(a.thumb_url)}" loading="lazy" alt="">
            <span class="recent-badge">${esc(usage[0] || '已识别')}</span>
          </div>
          <div class="recent-body">
            <div class="recent-caption">${esc(a.caption || a.filename)}</div>
            <div class="recent-meta"><span class="accent">${esc((a.analysis || {}).tags ? (a.analysis.tags.style || [])[0] || '' : '')}</span><span>·</span><span>${esc(relTime(a.analyzed_at))}</span></div>
          </div>
        </article>`;
    }).join('');
  }

  function renderEvents(events) {
    const host = $('#events-list');
    if (!events.length) {
      host.innerHTML = `<div class="activity-empty">还没有运行记录。</div>`;
      return;
    }
    host.innerHTML = events.map((e) => `
      <div class="activity-item ${esc(e.level)}">
        <span class="act-dot"></span>
        <span class="act-time" title="${esc(e.ts)}">${esc(fmtClock(e.ts))}</span>
        <span class="act-msg">${esc(e.message)}</span>
      </div>`).join('');
  }

  function updateTabCounts(d) {
    const s = d.stats;
    const counts = { done: s.done, total: s.total, pending: (s.pending || 0) + (s.processing || 0), failed: s.failed };
    $$('#lib-tabs [data-tab-count]').forEach((el) => {
      const k = el.dataset.tabCount;
      el.textContent = counts[k] ?? 0;
    });
  }

  function renderMeta(d) {
    if (state.metaRendered) return;
    state.metaRendered = true;
    const meta = d.meta;
    $('#category-list').innerHTML = meta.categories.map((c) => `
      <div class="category-item">
        <div class="cat-name">${esc(c.label)}<span class="cat-key">${esc(c.key)}</span></div>
        <div class="cat-hint">${esc(c.hint)}</div>
      </div>`).join('');
    $('#usage-pills').innerHTML = meta.usage_options.map((u) => `<span class="pill-accent">${esc(u)}</span>`).join('');
  }

  // ------------------------------------------------------------ library
  function libParams(extra = {}) {
    const lib = state.library;
    const p = new URLSearchParams();
    p.set('limit', String(lib.limit));
    p.set('offset', String(extra.offset ?? lib.offset));
    p.set('status', lib.status);
    if (lib.source) p.set('source_id', lib.source);
    if (lib.q.trim()) p.set('q', lib.q.trim());
    return p.toString();
  }

  async function loadLibrary(reset = false) {
    const lib = state.library;
    if (lib.loading) { lib.pendingReload = true; return; }
    lib.loading = true;
    if (reset) lib.offset = 0;
    try {
      const data = await api(`/api/assets?${libParams({ offset: lib.offset })}`);
      if (reset) lib.items = data.items;
      else lib.items = lib.items.concat(data.items);
      lib.total = data.total;
      lib.offset = lib.items.length;
      renderLibrary();
    } catch (err) {
      toast(`加载素材库失败：${err.message}`, 'error');
    } finally {
      lib.loading = false;
      if (lib.pendingReload) { lib.pendingReload = false; loadLibrary(true); }
    }
  }

  function renderLibrary() {
    const lib = state.library;
    const grid = $('#lib-grid');
    const empty = $('#lib-empty');
    const more = $('#lib-load-more');
    $('#lib-total').textContent = lib.loading && !lib.items.length ? '加载中…' : `共 ${lib.total} 条`;
    grid.innerHTML = lib.items.map(renderMediaCard).join('');
    if (!lib.items.length) {
      empty.classList.remove('hidden');
      const title = $('#lib-empty-title'), text = $('#lib-empty-text');
      if (lib.q.trim()) {
        title.textContent = '没有找到匹配的素材';
        text.textContent = '换一个更宽泛的说法试试；搜索会同时匹配描述、OCR 文字、标签和文件名。';
      } else if (lib.status === 'queue') {
        title.textContent = '队列里没有待处理的图片';
        text.textContent = '去「来源与范围」确认文件夹并点击扫描，或等自动增量扫描发现新截图。';
      } else if (lib.status === 'failed') {
        title.textContent = '没有失败的识别任务';
        text.textContent = '一切正常。失败任务会在这里列出，可在「参数与模型」页重试。';
      } else if (lib.status === 'all') {
        title.textContent = '素材库还是空的';
        text.textContent = '先在「来源与范围」里确认要扫描的文件夹，然后点击「扫描全部来源」。';
      } else {
        title.textContent = '还没有识别完成的素材';
        text.textContent = '先在「来源与范围」里确认要扫描的文件夹，然后点击「扫描全部来源」。';
      }
    } else {
      empty.classList.add('hidden');
    }
    more.classList.toggle('hidden', lib.items.length >= lib.total);
  }

  function renderMediaCard(a) {
    const status = a.status || 'pending';
    const label = STATUS_LABEL[status] || status;
    const analysis = a.analysis || null;
    const score = analysis && analysis.quality ? analysis.quality.score : null;
    const hasThumb = status !== 'missing';
    let title = a.caption || a.filename || '未命名';
    let desc = a.summary || '';
    let descCls = 'card-summary';
    if (status === 'pending') { title = a.filename; desc = '已入队，等待本地视觉模型处理。'; }
    else if (status === 'processing') { title = a.filename; desc = '本地视觉模型正在分析这张图…'; }
    else if (status === 'failed') { title = a.filename; desc = a.error || '识别失败，可在详情里重试。'; descCls = 'card-error'; }
    else if (status === 'missing') { title = a.filename; desc = '源文件已不在文件夹里，原有索引仍保留。'; }
    else if (!desc && !title) { desc = ''; }

    let tagsHtml = '';
    if (analysis) {
      const flat = flattenTags(analysis, true);
      const shown = flat.slice(0, 4);
      if (shown.length) {
        tagsHtml = `<div class="tag-row">${shown.map((t) => `<span class="tag ${t.cat === 'usage' ? 'usage' : ''}">${esc(t.name)}</span>`).join('')}${flat.length > 4 ? `<span class="tag more">+${flat.length - 4}</span>` : ''}</div>`;
      }
    }
    const dims = (a.width && a.height) ? `${a.width} × ${a.height}` : '—';
    const sourceName = a.source_name || `来源 #${a.source_id}`;
    return `
      <article class="media-card" data-id="${a.id}">
        <div class="thumb-wrap">
          <div class="thumb-placeholder">${icon('image')}</div>
          ${hasThumb ? `<img src="${esc(a.thumb_url)}" loading="lazy" alt="" onerror="this.remove()">` : ''}
          <span class="status-badge ${esc(status)}">${esc(label)}</span>
          ${score ? `<span class="score-badge"><span class="star">★</span>${esc(score)}</span>` : ''}
        </div>
        <div class="card-body">
          <h3 class="card-caption">${esc(title)}</h3>
          ${desc ? `<p class="${descCls}">${esc(desc)}</p>` : ''}
          ${tagsHtml}
          <div class="card-meta"><span>${esc(sourceName)}</span><span>${esc(dims)}</span></div>
        </div>
      </article>`;
  }

  function applyLibraryInputs() {
    const lib = state.library;
    lib.q = $('#lib-search').value || '';
    $('#lib-search-clear').classList.toggle('hidden', !lib.q);
    lib.source = $('#lib-source').value || '';
    $$('#lib-tabs .tab').forEach((t) => t.classList.toggle('active', t.dataset.status === lib.status));
  }

  // ------------------------------------------------------------ asset modal
  async function openAsset(id) {
    state.modalAsset = null;
    const modal = $('#asset-modal');
    modal.classList.remove('hidden');
    document.body.style.overflow = 'hidden';
    $('#modal-caption').textContent = '加载中…';
    try {
      const a = await api(`/api/assets/${id}`);
      state.modalAsset = a;
      renderAssetModal(a);
    } catch (err) {
      toast(`加载素材详情失败：${err.message}`, 'error');
      closeAssetModal();
    }
  }

  function renderAssetModal(a) {
    const status = a.status || 'pending';
    const analysis = a.analysis || null;
    const img = $('#modal-img');
    img.src = a.thumb_url;
    img.alt = a.caption || a.filename || '';
    const st = $('#modal-status');
    st.className = `status-badge static ${status}`;
    st.textContent = STATUS_LABEL[status] || status;
    $('#modal-id').textContent = `#${a.id} · ${a.source_name || ''}`;
    $('#modal-caption').textContent = a.caption || a.filename || '未命名';
    $('#modal-summary').textContent = a.summary || (status === 'failed' ? (a.error || '识别失败') : (status === 'done' ? '' : '这张素材尚未完成识别。'));

    const tagsHost = $('#modal-tags');
    if (analysis) {
      const labels = {};
      (state.overview?.meta?.categories || []).forEach((c) => { labels[c.key] = c.label; });
      tagsHost.innerHTML = CATEGORY_ORDER.map((cat) => {
        const names = (analysis.tags || {})[cat] || [];
        if (!names.length) return '';
        return `<div class="tag-group">
          <div class="tag-group-label">${esc(labels[cat] || cat)}<code>${esc(cat)}</code></div>
          <div class="pill-row">${names.map((n) => `<span class="tag ${cat === 'usage' ? 'usage' : ''}">${esc(n)}</span>`).join('')}</div>
        </div>`;
      }).join('');
    } else {
      tagsHost.innerHTML = '';
    }

    const ocrWrap = $('#modal-ocr-wrap');
    if (a.ocr_text) { ocrWrap.classList.remove('hidden'); $('#modal-ocr').textContent = a.ocr_text; }
    else ocrWrap.classList.add('hidden');

    const quality = $('#modal-quality');
    if (analysis && analysis.quality) {
      const score = clamp(Number(analysis.quality.score) || 0, 0, 5);
      const issues = analysis.quality.issues || [];
      quality.innerHTML = `<span>清晰度 / 可用性</span>
        <span class="quality-dots">${[1, 2, 3, 4, 5].map((i) => `<span class="q-dot ${i <= score ? 'on' : ''}"></span>`).join('')}</span>
        <span>${score} / 5</span>
        ${issues.length ? `<span class="quality-issues">问题：${esc(issues.join('、'))}</span>` : '<span class="quality-issues">未发现明显问题</span>'}`;
      quality.classList.remove('hidden');
    } else {
      quality.classList.add('hidden');
    }

    const meta = [
      ['文件名', a.filename],
      ['尺寸', a.width && a.height ? `${a.width} × ${a.height} · ${a.orientation || ''}` : '—'],
      ['格式 / 大小', `${(a.ext || '').replace('.', '').toUpperCase() || '—'} · ${fmtBytes(a.size_bytes)}`],
      ['来源', a.source_name || '—'],
      ['完整路径', a.path || '—', true],
      ['识别模型', a.model || '—'],
      ['识别耗时', a.elapsed_ms ? `${(a.elapsed_ms / 1000).toFixed(1)} 秒` : '—'],
      ['识别时间', a.analyzed_at ? fmtTime(a.analyzed_at) : '—'],
      ['提示词版本', a.prompt_version || '—'],
    ];
    $('#modal-meta').innerHTML = meta.map(([k, v, wide]) => `<div${wide ? ' style="grid-column:1/-1"' : ''}><dt>${esc(k)}</dt><dd>${esc(v ?? '—')}</dd></div>`).join('');

    const reBtn = $('#modal-reanalyze');
    reBtn.disabled = status === 'processing' || status === 'missing';
    $('#modal-copy-path').dataset.path = a.path || '';
  }

  function closeAssetModal() {
    const modal = $('#asset-modal');
    modal.classList.add('hidden');
    document.body.style.overflow = '';
    state.modalAsset = null;
  }

  // ------------------------------------------------------------ sources
  function renderSources() {
    const host = $('#sources-list');
    const d = state.overview;
    if (!d) { host.innerHTML = ''; return; }
    const sources = d.sources || [];
    if (!sources.length) {
      host.innerHTML = `<div class="empty"><div class="empty-mark">${icon('folder', 'big')}</div><h3>还没有扫描来源</h3><p>点击右上角「添加来源」，指向一个图片文件夹即可开始。</p></div>`;
      return;
    }
    host.innerHTML = sources.map((s) => {
      const st = s.stats || {};
      const include = (s.include || []).join(', ') || '—';
      const exclude = (s.exclude || []).length ? s.exclude.join(', ') : '无';
      return `<div class="source-card ${s.enabled ? '' : 'disabled'}" data-id="${s.id}">
        <div class="source-main">
          <div class="source-title-line">
            <div class="source-name">${esc(s.name)}</div>
            <span class="pill-badge ${s.enabled ? 'green' : 'gray'}">${s.enabled ? '已启用' : '已停用'}</span>
            <span class="pill-badge">仅图片</span>
            ${s.recursive ? '<span class="pill-badge">含子文件夹</span>' : '<span class="pill-badge">仅当前层</span>'}
          </div>
          <div class="source-path">${icon('folder')}<span>${esc(s.path)}</span></div>
          <div class="scope-chips">
            <span class="scope-chip">扩展名 <code>${esc(include)}</code></span>
            <span class="scope-chip">排除 <code>${esc(exclude)}</code></span>
            <span class="scope-chip">上次扫描 ${s.last_scan_at ? esc(fmtTime(s.last_scan_at)) : '尚未扫描'}</span>
          </div>
          <div class="source-stats">
            <div class="s-stat good"><strong>${st.done || 0}</strong><span>已识别</span></div>
            <div class="s-stat"><strong>${(st.pending || 0) + (st.processing || 0)}</strong><span>待处理</span></div>
            <div class="s-stat ${st.failed ? 'bad' : ''}"><strong>${st.failed || 0}</strong><span>失败</span></div>
            <div class="s-stat"><strong>${st.missing || 0}</strong><span>失效</span></div>
            <div class="s-stat"><strong>${st.total || 0}</strong><span>图片总数</span></div>
          </div>
        </div>
        <div class="source-actions">
          <button class="btn btn-primary" data-action="scan" data-id="${s.id}" type="button">${icon('refresh')}扫描</button>
          <button class="btn btn-ghost" data-action="toggle" data-id="${s.id}" type="button">${icon(s.enabled ? 'pause' : 'play')}${s.enabled ? '停用' : '启用'}</button>
          <button class="btn btn-ghost" data-action="edit" data-id="${s.id}" type="button">${icon('edit')}编辑范围</button>
          <button class="btn btn-ghost" data-action="delete" data-id="${s.id}" type="button">${icon('trash')}移除索引</button>
        </div>
      </div>`;
    }).join('');
  }

  function findSource(id) {
    return (state.overview?.sources || []).find((s) => Number(s.id) === Number(id));
  }

  function openSourceDialog(src) {
    state.sourceDialogId = src ? Number(src.id) : null;
    $('#source-dialog-title').textContent = src ? '编辑来源' : '添加来源';
    $('#src-id').value = src ? src.id : '';
    $('#src-name').value = src ? src.name : '';
    $('#src-path').value = src ? src.path : '';
    $('#src-recursive').checked = src ? !!src.recursive : true;
    $('#src-enabled').checked = src ? !!src.enabled : true;
    $('#src-include').value = src ? (src.include || []).join(', ') : '*.png, *.jpg, *.jpeg, *.webp, *.bmp';
    $('#src-exclude').value = src ? (src.exclude || []).join(', ') : '';
    $('#src-error').classList.add('hidden');
    $('#src-error').textContent = '';
    const dlg = $('#source-dialog');
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
    setTimeout(() => $('#src-name').focus(), 60);
  }

  function closeSourceDialog() {
    const dlg = $('#source-dialog');
    if (dlg.open) dlg.close(); else dlg.removeAttribute('open');
    state.sourceDialogId = null;
  }

  async function submitSourceForm(ev) {
    ev.preventDefault();
    const btn = $('#src-submit');
    const errBox = $('#src-error');
    errBox.classList.add('hidden');
    const payload = {
      name: $('#src-name').value.trim(),
      path: $('#src-path').value.trim(),
      types: ['image'],
      recursive: $('#src-recursive').checked,
      enabled: $('#src-enabled').checked,
      include: $('#src-include').value,
      exclude: $('#src-exclude').value,
    };
    btn.disabled = true;
    try {
      if (state.sourceDialogId) {
        await api(`/api/sources/${state.sourceDialogId}`, { method: 'PUT', body: payload });
        toast('来源已保存，正在按新范围扫描', 'success');
      } else {
        await api('/api/sources', { method: 'POST', body: payload });
        toast('来源已添加，正在扫描', 'success');
      }
      closeSourceDialog();
      await refreshOverview();
      if (state.view === 'library') loadLibrary(true);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove('hidden');
    } finally {
      btn.disabled = false;
    }
  }

  // ------------------------------------------------------------ settings
  function populateSettings() {
    const d = state.overview;
    if (!d) return;
    const s = d.settings;
    const sel = $('#set-model');
    const models = Array.from(new Set([s.model, ...((d.ollama.models || []).map((m) => m.name))]));
    const sig = models.join('|');
    if (sel.dataset.sig !== sig) {
      sel.innerHTML = models.map((name) => {
        const installed = (d.ollama.models || []).some((m) => m.name === name);
        return `<option value="${esc(name)}">${esc(name)}${installed ? '' : '（未安装）'}</option>`;
      }).join('');
      sel.dataset.sig = sig;
    }
    sel.value = s.model;
    $('#set-max-edge').value = s.max_edge;
    $('#set-num-ctx').value = s.num_ctx;
    $('#set-max-tags').value = s.max_tags;
    $('#set-rescan').value = s.auto_rescan_minutes;
    $('#set-auto-process').checked = !!s.auto_process;
    $('#set-instruction').value = s.custom_instruction || '';
    state.settingsDirty = false;
    $('#settings-dirty-note').classList.add('hidden');
    updateSettingsModelStatus();
  }

  function updateSettingsModelStatus() {
    const d = state.overview;
    if (!d) return;
    const el = $('#settings-model-status');
    const sel = $('#set-model');
    const chosen = sel.value;
    const installed = (d.ollama.models || []).some((m) => m.name === chosen);
    if (!d.ollama.ok) {
      el.textContent = '⚠ Ollama 未连接：请确认 Ollama 已启动（http://127.0.0.1:11434）。';
      el.style.color = '#ffb0a3';
    } else if (!installed) {
      el.textContent = `⚠ Ollama 中没有模型「${chosen}」，需要先拉取或换一个已安装的模型。`;
      el.style.color = '#ffce74';
    } else {
      el.textContent = `✓ 已安装 · Ollama ${d.ollama.version ? 'v' + d.ollama.version : ''} · 单路串行队列`;
      el.style.color = '';
    }
  }

  function updateSettingsButtons(d) {
    const s = d.stats;
    $('#btn-retry-failed').disabled = !(s.failed > 0);
    $('#btn-reanalyze-all').disabled = !(s.done > 0) || !!(d.worker && d.worker.busy);
  }

  async function saveSettings(ev) {
    ev.preventDefault();
    const payload = {
      model: $('#set-model').value,
      max_edge: Number($('#set-max-edge').value),
      num_ctx: Number($('#set-num-ctx').value),
      max_tags: Number($('#set-max-tags').value),
      auto_process: $('#set-auto-process').checked,
      auto_rescan_minutes: Number($('#set-rescan').value),
      custom_instruction: $('#set-instruction').value,
    };
    const btn = $('#btn-save-settings');
    btn.disabled = true;
    try {
      await api('/api/settings', { method: 'POST', body: payload });
      state.settingsDirty = false;
      $('#settings-dirty-note').classList.add('hidden');
      toast('参数已保存，对新任务生效', 'success');
      await refreshOverview();
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = false;
    }
  }

  // ------------------------------------------------------------ AI view
  function renderAI() {
    const d = state.overview;
    if (!d) return;
    const base = window.location.origin;
    const baseDir = d.app.base_dir || '';
    const py = d.app.python_exe || 'python';
    $('#ai-endpoint').textContent = base;
    const cfgObj = { mcpServers: { 'media-index': { command: py, args: [baseDir + '\\mcp_server.py'] } } };
    $('#mcp-config').textContent = JSON.stringify(cfgObj, null, 2);
    const clone = `"${py}" "${baseDir}\\query.py" search "深色 界面 对话"`;
    const stats = `"${py}" "${baseDir}\\query.py" stats`;
    $('#cli-example').textContent = `# 搜索特征库（输出 JSON，AI 可直接解析）\n${clone}\n\n# 查看索引统计\n${stats}`;
    $('#http-example').textContent = `GET ${base}/api/assets?q=${encodeURIComponent('深色 界面')}&status=done\nGET ${base}/api/assets/1\nGET ${base}/api/overview`;
  }

  // ------------------------------------------------------------ events
  function bindEvents() {
    $$('.nav-item').forEach((b) => b.addEventListener('click', () => switchView(b.dataset.view)));
    document.addEventListener('click', (e) => {
      const go = e.target.closest('[data-goto]');
      if (go) switchView(go.dataset.goto);
    });

    $('#top-worker-btn').addEventListener('click', async () => {
      const action = $('#top-worker-btn').dataset.action;
      if (action !== 'start' && action !== 'pause') return;
      try {
        await api(`/api/worker/${action}`, { method: 'POST' });
        toast(action === 'start' ? '继续识别队列' : '已暂停：当前图片完成后不再领取新任务', 'info');
        refreshOverview();
      } catch (err) { toast(err.message, 'error'); }
    });
    $('#btn-refresh-events').addEventListener('click', refreshOverview);

    // hero + recent + library clicks
    $('#recent-strip').addEventListener('click', (e) => {
      const item = e.target.closest('[data-recent-id]');
      if (item) openAsset(Number(item.dataset.recentId));
    });
    $('#lib-grid').addEventListener('click', (e) => {
      const card = e.target.closest('.media-card');
      if (card) openAsset(Number(card.dataset.id));
    });

    // library filters
    const searchDebounced = debounce(() => {
      state.library.q = $('#lib-search').value || '';
      $('#lib-search-clear').classList.toggle('hidden', !state.library.q);
      loadLibrary(true);
    }, 320);
    $('#lib-search').addEventListener('input', searchDebounced);
    $('#lib-search-clear').addEventListener('click', () => {
      $('#lib-search').value = '';
      $('#lib-search-clear').classList.add('hidden');
      state.library.q = '';
      loadLibrary(true);
    });
    $('#lib-tabs').addEventListener('click', (e) => {
      const tab = e.target.closest('.tab');
      if (!tab) return;
      state.library.status = tab.dataset.status;
      applyLibraryInputs();
      loadLibrary(true);
    });
    $('#lib-source').addEventListener('change', () => {
      state.library.source = $('#lib-source').value || '';
      loadLibrary(true);
    });
    $('#lib-load-more').addEventListener('click', () => { loadLibrary(false); });

    // asset modal
    $('#modal-close').addEventListener('click', closeAssetModal);
    $('#asset-modal').addEventListener('click', (e) => { if (e.target === $('#asset-modal')) closeAssetModal(); });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        if (!$('#asset-modal').classList.contains('hidden')) closeAssetModal();
        else if ($('#source-dialog').open) closeSourceDialog();
      }
    });
    $('#modal-reanalyze').addEventListener('click', async () => {
      const a = state.modalAsset;
      if (!a) return;
      const btn = $('#modal-reanalyze');
      btn.disabled = true;
      try {
        await api(`/api/assets/${a.id}/reanalyze`, { method: 'POST' });
        toast('已重新排队，将按当前参数分析', 'success');
        closeAssetModal();
        refreshOverview();
      } catch (err) { toast(err.message, 'error'); btn.disabled = false; }
    });
    $('#modal-copy-path').addEventListener('click', async () => {
      const path = $('#modal-copy-path').dataset.path || '';
      toast((await copyText(path)) ? '路径已复制' : '复制失败，请手动选择路径', (path ? 'info' : 'error'));
    });

    // sources
    $('#btn-add-source').addEventListener('click', () => openSourceDialog(null));
    $('#btn-scan-all').addEventListener('click', async () => {
      try {
        const r = await api('/api/scan', { method: 'POST', body: {} });
        toast(r.started ? '已开始扫描全部启用的来源' : '已有扫描任务在进行', 'info');
        refreshOverview();
      } catch (err) { toast(err.message, 'error'); }
    });
    $('#sources-list').addEventListener('click', async (e) => {
      const btn = e.target.closest('button[data-action]');
      if (!btn) return;
      const id = Number(btn.dataset.id);
      const src = findSource(id);
      if (!src) return;
      const action = btn.dataset.action;
      if (action === 'edit') { openSourceDialog(src); return; }
      if (action === 'scan') {
        try {
          const r = await api('/api/scan', { method: 'POST', body: { source_id: id } });
          toast(r.started ? `已开始扫描「${src.name}」` : '已有扫描任务在进行', 'info');
          refreshOverview();
        } catch (err) { toast(err.message, 'error'); }
        return;
      }
      if (action === 'toggle') {
        try {
          await api(`/api/sources/${id}`, { method: 'PUT', body: { enabled: !src.enabled } });
          toast(src.enabled ? `已停用「${src.name}」` : `已启用「${src.name}」`, 'info');
          refreshOverview();
        } catch (err) { toast(err.message, 'error'); }
        return;
      }
      if (action === 'delete') {
        const ok = window.confirm(`移除来源「${src.name}」的索引？\n\n只移除索引与已生成的缩略图记录，不会删除或改动原文件夹。`);
        if (!ok) return;
        try {
          await api(`/api/sources/${id}`, { method: 'DELETE' });
          toast('索引来源已移除', 'info');
          refreshOverview();
        } catch (err) { toast(err.message, 'error'); }
      }
    });
    $('#source-form').addEventListener('submit', submitSourceForm);
    $('#src-cancel').addEventListener('click', closeSourceDialog);
    $('#src-close').addEventListener('click', closeSourceDialog);
    $('#source-dialog').addEventListener('cancel', () => { state.sourceDialogId = null; });

    // settings
    const form = $('#settings-form');
    form.addEventListener('input', (e) => {
      if (!e.target.matches('[data-setting]')) return;
      state.settingsDirty = true;
      $('#settings-dirty-note').classList.remove('hidden');
      if (e.target.id === 'set-model') updateSettingsModelStatus();
    });
    form.addEventListener('change', (e) => {
      if (e.target.id === 'set-model') updateSettingsModelStatus();
    });
    form.addEventListener('submit', saveSettings);
    $('#btn-retry-failed').addEventListener('click', async () => {
      try {
        const r = await api('/api/retry-failed', { method: 'POST' });
        toast(r.requeued ? `已把 ${r.requeued} 个失败项重新排队` : '没有需要重试的失败项', 'info');
        refreshOverview();
      } catch (err) { toast(err.message, 'error'); }
    });
    $('#btn-reanalyze-all').addEventListener('click', async () => {
      const ok = window.confirm('把全部已识别素材重新排队，按当前模型和指令重新分析一遍？\n\n这会花费较长时间，但不会改动原始文件。');
      if (!ok) return;
      try {
        const r = await api('/api/reanalyze-all', { method: 'POST', body: { confirm: true } });
        toast(`已重新排队 ${r.requeued} 张素材`, 'success');
        refreshOverview();
      } catch (err) { toast(err.message, 'error'); }
    });

    // AI copy buttons
    $('#btn-copy-mcp').addEventListener('click', async () => {
      toast((await copyText($('#mcp-config').textContent)) ? 'MCP 配置已复制' : '复制失败', 'info');
    });
    $('#btn-copy-cli').addEventListener('click', async () => {
      toast((await copyText($('#cli-example').textContent)) ? '命令已复制' : '复制失败', 'info');
    });
  }

  function init() {
    bindEvents();
    const hash = (location.hash || '').replace('#', '');
    switchView(VIEW_META[hash] ? hash : 'overview', false);
    refreshOverview();
    setInterval(refreshOverview, 2000);
    // refresh elapsed seconds of the current job while visible
    setInterval(() => {
      const w = state.overview && state.overview.worker;
      if (w && w.busy && w.current && state.view === 'overview') {
        const started = w.current.started_at ? new Date(w.current.started_at).getTime() : Date.now();
        const el = Math.max(0, Math.floor((Date.now() - started) / 1000));
        const sub = $('#queue-current-sub');
        if (sub) sub.textContent = `本地模型识别中 · 已用 ${el} 秒 · 完成后自动写入特征库`;
      }
    }, 1000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
