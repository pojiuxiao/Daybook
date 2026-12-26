/* 资产台账前端（2026-12-04 按「物序」原型重做）
   —— 列表筛选 / 搜索、资产详情抽屉、登记弹窗、通用操作弹窗、KPI 计数动画。
   全部原生 JS，无依赖。 */
(function () {
  'use strict';

  var app = document.querySelector('.asset-app');
  if (!app) return;

  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  var canManage = app.dataset.manage === '1';
  var today = new Date().toISOString().slice(0, 10);

  /* ------------------------------------------------------------ KPI 计数 */
  function animateCount(el) {
    var to = Number(el.dataset.count || 0);
    var reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduce) { el.textContent = to; return; }
    var start = performance.now();
    var dur = 620;
    function tick(now) {
      var p = Math.min(1, (now - start) / dur);
      var eased = 1 - Math.pow(1 - p, 3);
      el.textContent = Math.round(to * eased);
      if (p < 1) requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }
  $$('[data-count]', app).forEach(animateCount);

  /* ------------------------------------------------------------ 通用列表筛选 */
  function initList(cfg) {
    var tbody = $(cfg.rows);
    if (!tbody) return;
    var rows = $$('tr[data-status]', tbody);
    if (!rows.length) return;
    var chips = $$(cfg.chips + ' .chip');
    var search = cfg.search ? $(cfg.search) : null;
    var state = { filter: 'all', query: '', expanded: false };
    var LIMIT = cfg.limit || 0;
    var foot = cfg.foot ? $(cfg.foot) : null;
    var more = cfg.more ? $(cfg.more) : null;
    var exportLink = cfg.exportLink ? $(cfg.exportLink) : null;
    var printLink = cfg.printLink ? $(cfg.printLink) : null;

    /* 导出 / 打印要跟列表所见一致：把搜索词和状态筛选同步到链接。
       质保是列表页专用筛选，服务端导出/打印同样支持 warranty=1。 */
    function syncDataLinks() {
      var params = [];
      if (state.query) params.push('kw=' + encodeURIComponent(state.query));
      if (state.filter === 'warranty') params.push('warranty=1');
      else if (state.filter !== 'all' && state.filter !== 'stale') {
        params.push('status=' + encodeURIComponent(state.filter));
      }
      var qs = params.length ? '?' + params.join('&') : '';
      if (exportLink) exportLink.href = '/assets/export.xlsx' + qs;
      if (printLink) {
        var pparams = params.slice();
        if (cfg.scope === 'flows') {
          pparams = pparams.filter(function (p) { return p.indexOf('warranty=') !== 0; });
          pparams.push('scope=flows');
        }
        printLink.href = '/assets/print' + (pparams.length ? '?' + pparams.join('&') : '');
      }
    }

    function matchFilter(tr) {
      var f = state.filter;
      if (f === 'all') return true;
      if (f === 'warranty') return tr.dataset.warranty === 'soon' || tr.dataset.warranty === 'expired';
      if (f === 'stale') return tr.dataset.stale === '1';
      return tr.dataset.status === f;
    }

    function apply() {
      var matched = 0;
      rows.forEach(function (tr) {
        var ok = matchFilter(tr) && (!state.query || (tr.dataset.search || '').indexOf(state.query) >= 0);
        tr.dataset.match = ok ? '1' : '0';
        if (ok) matched += 1;
      });
      var shown = 0;
      rows.forEach(function (tr) {
        if (tr.dataset.match !== '1') { tr.classList.add('is-hidden'); return; }
        if (LIMIT && !state.expanded && shown >= LIMIT) { tr.classList.add('is-hidden'); return; }
        tr.classList.remove('is-hidden');
        shown += 1;
      });
      if (foot) foot.textContent = matched ? ('显示 ' + shown + ' / ' + matched + ' 项') : '无匹配结果';
      if (more) {
        more.style.display = matched > LIMIT ? '' : 'none';
        more.textContent = state.expanded ? '收起' : ('展开全部 ' + matched + ' 项');
      }
      var emptyLine = $('.list-empty', tbody);
      if (emptyLine) emptyLine.style.display = matched ? 'none' : '';
      syncDataLinks();
    }

    chips.forEach(function (chip) {
      chip.addEventListener('click', function () {
        chips.forEach(function (c) { c.classList.remove('active'); });
        chip.classList.add('active');
        state.filter = chip.dataset.filter || 'all';
        state.expanded = false;
        apply();
      });
    });

    if (search) {
      search.addEventListener('input', function () {
        state.query = search.value.trim().toLowerCase();
        state.expanded = state.query.length > 0;
        apply();
      });
    }
    if (more) {
      more.addEventListener('click', function () {
        state.expanded = !state.expanded;
        apply();
      });
    }

    var focus = app.dataset.focus;
    if (focus) {
      var target = chips.filter(function (c) { return c.dataset.filter === focus; })[0];
      if (target) target.click();
    }
    apply();
    return { refresh: apply };
  }

  initList({
    rows: '#assetRows', chips: '#assetChips', search: '#assetSearch',
    foot: '#assetFootMeta', more: '#assetExpand', limit: 8,
    exportLink: '#assetExport', printLink: '#assetPrint', scope: 'assets'
  });
  initList({
    rows: '#flowRows', chips: '#flowChips', search: '#flowSearch',
    printLink: '#assetPrint', scope: 'flows'
  });
  initList({ rows: '#repairRows', chips: '#repairChips', search: '#repairSearch' });
  initList({ rows: '#scrapRows', chips: '#scrapChips', search: '#scrapSearch' });
  initList({ rows: '#voucherRows', chips: '#voucherChips', search: '#voucherSearch' });

  /* ------------------------------------------------------------ 抽屉 */
  var drawer = $('#assetDrawer');
  var backdrop = $('#drawerBackdrop');
  var lastFocus = null;

  function openDrawer(target) {
    if (!drawer) return;
    // target 可以是资产 ID，也可以是完整片段地址（维修单 / 报废单详情）
    var url = String(target).indexOf('/') >= 0
      ? String(target)
      : '/assets/' + target + '/drawer';
    lastFocus = document.activeElement;
    drawer.setAttribute('aria-hidden', 'false');
    drawer.classList.add('open');
    if (backdrop) backdrop.classList.add('open');
    drawer.innerHTML = '<div class="drawer-error">加载中…</div>';
    fetch(url, { credentials: 'same-origin' })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.text();
      })
      .then(function (html) { drawer.innerHTML = html; })
      .catch(function () {
        drawer.innerHTML = '<div class="drawer-error">加载失败，请刷新后重试。</div>';
      });
  }

  function closeDrawer() {
    if (!drawer) return;
    drawer.classList.remove('open');
    drawer.setAttribute('aria-hidden', 'true');
    if (backdrop) backdrop.classList.remove('open');
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }

  function closeAllModals() {
    $$('.modal.open', app).forEach(function (m) {
      m.classList.remove('open');
      m.setAttribute('aria-hidden', 'true');
    });
  }

  document.addEventListener('click', function (e) {
    var opener = e.target.closest('[data-drawer]');
    if (opener) {
      e.preventDefault();
      openDrawer(opener.dataset.drawer);
      return;
    }
    var row = e.target.closest('#assetRows tr[data-id]');
    if (row && !e.target.closest('a,button,form,input,select')) {
      openDrawer(row.dataset.id);
      return;
    }
    // 维修 / 报废列表：整行点开对应单据详情（按钮、链接、表单不拦）
    var docRow = e.target.closest('tr[data-drawer-url]');
    if (docRow && !e.target.closest('a,button,form,input,select,textarea,label')) {
      openDrawer(docRow.dataset.drawerUrl);
      return;
    }
    if (e.target.closest('[data-drawer-close]')) { closeDrawer(); return; }
    if (e.target === backdrop) { closeDrawer(); return; }
    if (e.target.closest('[data-close-modal]')) { closeAllModals(); return; }
    if (e.target.classList && e.target.classList.contains('modal')) { closeAllModals(); }
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { closeAllModals(); closeDrawer(); return; }
    if (e.key === '/' && !/input|textarea|select/i.test(document.activeElement.tagName)) {
      var s = $('#assetSearch') || $('#flowSearch') || $('#repairSearch') || $('#scrapSearch') || $('#voucherSearch');
      if (s) { e.preventDefault(); s.focus(); }
    }
  });

  /* ------------------------------------------------------------ 弹窗 */
  function setAssetHint(select) {
    var form = select.closest('form');
    if (!form) return;
    var hint = $('[data-asset-hint]', form);
    var opt = select.options[select.selectedIndex];
    if (hint) {
      hint.textContent = opt && opt.value
        ? '当前 ' + (opt.dataset.status || '—') + ' · ' + (opt.dataset.location || '—') + ' · ' + (opt.dataset.user || '—')
        : '选择资产后显示当前状态与位置';
    }
    var priceId = select.dataset.priceHint;
    if (priceId) {
      var box = document.getElementById(priceId);
      if (box) {
        var p = opt && opt.value ? Number(opt.dataset.price || 0) : 0;
        box.value = opt && opt.value ? '¥' + p.toLocaleString('zh-CN', { maximumFractionDigits: 0 }) : '—';
      }
    }
  }

  function activeKindSelect(form) {
    var inSel = $('[data-kind-in]', form);
    var outSel = $('[data-kind-out]', form);
    if (inSel && !inSel.disabled) return inSel;
    if (outSel && !outSel.disabled) return outSel;
    return null;
  }

  function filterAssetsByKind(form) {
    var kindSel = activeKindSelect(form);
    var assetSel = $('select[name="asset_id"]', form);
    if (!kindSel || !assetSel) return;
    var opt = kindSel.options[kindSel.selectedIndex];
    var allow = (opt && opt.dataset.allow || '').split(',').filter(Boolean);
    var currentOk = false;
    $$('option', assetSel).forEach(function (o) {
      if (!o.value) return;
      var ok = !allow.length || allow.indexOf(o.dataset.statusKey) >= 0;
      o.hidden = !ok;
      o.disabled = !ok;
      if (o.selected && ok) currentOk = true;
    });
    if (!currentOk && assetSel.value) assetSel.value = '';
    setAssetHint(assetSel);
  }

  function syncFlowDirection(form, dir) {
    var inSel = $('[data-kind-in]', form);
    var outSel = $('[data-kind-out]', form);
    if (inSel) inSel.disabled = dir === 'out';
    if (outSel) outSel.disabled = dir === 'in';
    var partyLabel = $('[data-party-label]', form);
    var party = $('[data-party]', form);
    var loc = $('[data-location]', form);
    var toDept = $('[data-to-dept]', form);
    var submit = $('[data-flow-submit]', form);
    var claim = form.hasAttribute('data-claim');   // 其它科室的「申领」表单：只有出库一种方向
    if (partyLabel) partyLabel.textContent = dir === 'in' ? '供应商 / 来源 *' : '领用人 / 去向 *';
    if (party) party.placeholder = dir === 'in' ? '如：京东企业购' : '如：苏芮 · 市场部';
    if (loc) loc.placeholder = dir === 'in' ? '如：1F 收货区' : '如：4F 大会议室';
    if (toDept) toDept.hidden = dir !== 'out';
    if (submit && !claim) submit.textContent = dir === 'in' ? '确认入库' : '确认出库';
    syncExpected(form);
    filterAssetsByKind(form);
  }

  function syncExpected(form) {
    var wrap = $('[data-expected]', form);
    if (!wrap) return;
    var outSel = $('[data-kind-out]', form);
    var isBorrow = !!(outSel && !outSel.disabled && outSel.value === 'borrow');
    wrap.hidden = !isBorrow;
    var input = $('input', wrap);
    if (input) {
      input.required = isBorrow;
      // 不是借用就别把残留日期带进单据（切回领用即清空）
      if (!isBorrow) input.value = '';
    }
  }

  function bindFlowForm(form) {
    $$('input[name="direction"]', form).forEach(function (r) {
      r.addEventListener('change', function () { syncFlowDirection(form, r.value); });
    });
    var outSel = $('[data-kind-out]', form);
    if (outSel) outSel.addEventListener('change', function () {
      syncExpected(form);          // 领用 / 借用切换要带出「预计归还日期」
      filterAssetsByKind(form);
    });
    var inSel = $('[data-kind-in]', form);
    if (inSel) inSel.addEventListener('change', function () {
      syncExpected(form);
      filterAssetsByKind(form);
    });
    // 进页面先按当前方向刷一次：申领表单没有方向单选（固定出库），
    // 靠这一句把「预计归还」等按类型显隐的字段初始化对。
    var checked = $('input[name="direction"]:checked', form);
    syncFlowDirection(form, checked ? checked.value : 'out');
  }

  function openModal(name, opts) {
    opts = opts || {};
    var modal = $('#modal-' + name);
    if (!modal) return;
    var form = $('form', modal);
    if (form) form.reset();
    var preSelect = null;
    if (opts.assetId && form) {
      preSelect = $('select[name="asset_id"]', form);
      if (preSelect) preSelect.value = String(opts.assetId);
    }
    if (name === 'flow' && form) {
      var dir = opts.direction === 'out' ? 'out' : 'in';
      var radio = $('input[name="direction"][value="' + dir + '"]', form);
      if (radio) radio.checked = true;
      var opt = preSelect ? preSelect.options[preSelect.selectedIndex] : null;
      var st = opt ? (opt.dataset.statusKey || '') : '';
      var inKind = { pending_in: 'purchase', borrowed: 'return', in_use: 'return', repairing: 'repair_back' }[st] || 'purchase';
      var outKind = 'issue';
      var kindSel = dir === 'in' ? $('[data-kind-in]', form) : $('[data-kind-out]', form);
      if (kindSel) kindSel.value = dir === 'in' ? inKind : outKind;
      syncFlowDirection(form, dir);
      if (preSelect) setAssetHint(preSelect);
    }
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    var first = $('select, input:not([type=radio]):not([type=hidden]), textarea', modal);
    if (first) setTimeout(function () { first.focus(); }, 60);
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-modal]');
    if (!btn) return;
    e.preventDefault();
    openModal(btn.dataset.modal, {
      direction: btn.dataset.direction || 'in',
      assetId: btn.dataset.asset || ''
    });
  });

  $$('form[data-flow-form]', app).forEach(bindFlowForm);
  $$('select[data-asset-select]', app).forEach(function (sel) {
    sel.addEventListener('change', function () { setAssetHint(sel); });
    setAssetHint(sel);
  });

  /* ------------------------------------------------------------ 通用操作弹窗 */
  var actionModal = $('#modal-action');
  var actionForm = $('#actionForm');

  document.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-action-post]');
    if (!btn || !actionModal || !actionForm) return;
    e.preventDefault();
    actionForm.action = btn.dataset.actionPost;
    $('#actionTitle').textContent = btn.dataset.actionTitle || '确认操作';
    $('#actionSub').textContent = btn.dataset.actionSub || '请填写必要信息。';
    var needReason = btn.dataset.actionReason === '1';
    var reasonWrap = $('#actionReasonWrap');
    var reason = $('#actionReason');
    if (reasonWrap) reasonWrap.hidden = false;
    if (reason) { reason.required = needReason; reason.value = ''; }
    $('#actionReasonLabel').textContent = needReason ? '理由 *' : '理由';

    $$('[data-action-field]', actionModal).forEach(function (wrap) {
      var input = $('input', wrap);
      var on = wrap.dataset.actionField === btn.dataset.actionField && !!btn.dataset.actionField;
      wrap.hidden = !on;
      if (input) {
        input.disabled = !on;
        input.value = '';
        if (on) {
          input.placeholder = btn.dataset.actionFieldPlaceholder || '';
        }
      }
    });
    actionModal.classList.add('open');
    actionModal.setAttribute('aria-hidden', 'false');
  });

  /* ------------------------------------------------------------ 抽屉里的弹窗：关抽屉 */
  document.addEventListener('click', function (e) {
    if (e.target.closest('.drawer [data-modal]')) {
      setTimeout(closeDrawer, 0);
    }
  });

  /* ------------------------------------------------------------ 提示条自动淡出 */
  $$('.flash.ok', app).forEach(function (el) {
    setTimeout(function () {
      el.style.transition = 'opacity .4s';
      el.style.opacity = '0';
      setTimeout(function () { el.style.display = 'none'; }, 420);
    }, 4200);
  });

  /* ------------------------------------------------------------ 老链接 ?open=ID */
  var openId = Number(app.dataset.open || 0);
  if (openId) {
    setTimeout(function () { openDrawer(openId); }, 120);
  }
})();
