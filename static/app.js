'use strict';

(() => {
  /* ==========================================================================
     Durum Yönetimi & Yardımcı Sabitler
     ========================================================================== */
  const state = {
    status: null,
    products: [],
    rules: [],
    rejected: [],
    rejectedStats: null,
    notifications: [],
    activeTab: 'tab-products',
    productFilter: 'all',
    productSearch: '',
    rejectedFilter: 'all',
    rejectedSearch: '',
    sort: { colIndex: null, direction: 'descending' },
    activeModalProductId: null,
    activeModalChartData: null,
    wasScanning: false,
    pollTimer: null,
    rulesWordFormat: 'array',
    savingTargets: new Set(),
    confirmCallback: null,
  };

  const trCollator = new Intl.Collator('tr', { numeric: true, sensitivity: 'base' });
  const tlFormatter = new Intl.NumberFormat('tr-TR', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const tlCompactFormatter = new Intl.NumberFormat('tr-TR', {
    maximumFractionDigits: 0,
  });
  const darkMediaQuery = window.matchMedia('(prefers-color-scheme: dark)');

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  /* ==========================================================================
     Güvenlik (XSS Koruması) & Biçimlendirme Yardımcıları
     ========================================================================== */
  function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function safeUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== 'string') return '';
    const trimmed = rawUrl.trim();
    try {
      const parsed = new URL(trimmed, window.location.origin);
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        return parsed.href;
      }
    } catch {
      return '';
    }
    return '';
  }

  function toNumber(val) {
    if (val === null || val === undefined || val === '') return null;
    const n = Number(val);
    return Number.isFinite(n) ? n : null;
  }

  function toPositivePrice(val) {
    const n = toNumber(val);
    return n !== null && n > 0 ? n : null;
  }

  function formatTL(val) {
    const n = toNumber(val);
    if (n === null) return '—';
    return `${tlFormatter.format(n)} TL`;
  }

  function formatTLCompact(val) {
    const n = toNumber(val);
    if (n === null) return '—';
    return `${tlCompactFormatter.format(Math.round(n))} TL`;
  }

  function parseDate(raw) {
    if (!raw) return null;
    if (raw instanceof Date) return Number.isNaN(raw.getTime()) ? null : raw;
    let str = String(raw).trim();
    if (!str) return null;
    // SQLite "YYYY-MM-DD HH:MM:SS" biçimini ISO uyumlu hale getir
    if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(str) && !str.includes('T')) {
      str = str.replace(' ', 'T');
    }
    const d = new Date(str);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function formatDateTime(raw) {
    const d = parseDate(raw);
    if (!d) return '—';
    return d.toLocaleString('tr-TR', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  function formatShortDate(raw) {
    const d = parseDate(raw);
    if (!d) return '—';
    return d.toLocaleDateString('tr-TR', {
      day: '2-digit',
      month: 'short',
    });
  }

  function formatShortDateTime(raw) {
    const d = parseDate(raw);
    if (!d) return '—';
    return d.toLocaleString('tr-TR', {
      day: '2-digit',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  function formatRelativeTime(raw) {
    const d = parseDate(raw);
    if (!d) return 'Henüz yok';
    const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
    if (diffSec < 0) return formatShortDateTime(d);
    if (diffSec < 45) return 'Az önce';
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)} dk önce`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} sa önce`;
    return formatShortDateTime(d);
  }

  function toWordList(val) {
    if (!val) return [];
    if (Array.isArray(val)) {
      return val.map((x) => String(x).trim()).filter(Boolean);
    }
    if (typeof val === 'string') {
      const trimmed = val.trim();
      if (!trimmed) return [];
      if (trimmed.startsWith('[')) {
        try {
          const parsed = JSON.parse(trimmed);
          if (Array.isArray(parsed)) {
            return parsed.map((x) => String(x).trim()).filter(Boolean);
          }
        } catch {
          // Virgülle ayrılmış metin olarak devam et
        }
      }
      return trimmed
        .split(/[,;\n]+/)
        .map((x) => x.trim())
        .filter(Boolean);
    }
    return [];
  }

  function parseOffers(rawOffers) {
    if (!rawOffers) return [];
    let list = rawOffers;
    if (typeof rawOffers === 'string') {
      try {
        list = JSON.parse(rawOffers);
      } catch {
        return [];
      }
    }
    if (!Array.isArray(list)) return [];
    return list
      .map((item) => {
        if (!item || typeof item !== 'object') return null;
        const price = toNumber(item.price ?? item.tl ?? item.amount ?? item.fiyat);
        const store = String(
          item.store ?? item.seller ?? item.merchant ?? item.shop ?? item.name ?? item.magaza ?? 'Mağaza'
        ).trim();
        const url = safeUrl(item.url ?? item.link ?? item.href ?? '');
        const shipping = item.shipping ?? item.kargo ?? '';
        const isAmazon = Boolean(item.is_amazon) || /amazon/i.test(store);
        if (price === null || price <= 0) return null;
        return { store, price, url, shipping: String(shipping || '').trim(), isAmazon };
      })
      .filter(Boolean)
      .sort((a, b) => a.price - b.price);
  }

  /* ==========================================================================
     Toast Bildirim Sistemi
     ========================================================================== */
  function showToast(message, type = 'info', duration = 4200) {
    const container = $('#toast-container');
    if (!container) return;

    const icons = {
      success: '✅',
      error: '❌',
      warning: '⚠️',
      info: 'ℹ️',
    };

    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.innerHTML = `
      <span aria-hidden="true">${icons[type] || icons.info}</span>
      <span>${escapeHtml(message)}</span>
      <button type="button" class="toast-close" aria-label="Bildirimi kapat">&times;</button>
    `;

    const remove = () => {
      if (toast.isConnected) toast.remove();
    };

    toast.querySelector('.toast-close').addEventListener('click', remove);
    container.appendChild(toast);

    if (duration > 0) {
      window.setTimeout(remove, duration);
    }
  }

  /* ==========================================================================
     API İstemcisi
     ========================================================================== */
  async function apiFetch(url, options = {}) {
    const config = {
      headers: {
        Accept: 'application/json',
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {}),
      },
      ...options,
    };

    let response;
    try {
      response = await fetch(url, config);
    } catch {
      throw new Error('Sunucuya ulaşılamadı. Bot servisinin çalıştığından emin olun.');
    }

    let data = null;
    const contentType = response.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
      try {
        data = await response.json();
      } catch {
        data = null;
      }
    } else {
      const text = await response.text();
      data = text ? { message: text } : null;
    }

    if (!response.ok) {
      const msg =
        (data && (data.detail || data.error || data.message)) ||
        `Sunucu hatası (HTTP ${response.status})`;
      throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    }

    return data;
  }

  /* ==========================================================================
     Tema Yönetimi (dark-mode & dark-mode-toggle rehberi)
     ========================================================================== */
  function getStoredTheme() {
    try {
      const v = localStorage.getItem('color-scheme');
      return v === 'light' || v === 'dark' ? v : 'system';
    } catch {
      return 'system';
    }
  }

  function updateSystemThemeLabel() {
    const labelEl = $('#theme-system-label');
    const sysBtn = $('.theme-btn[data-theme-value="system"]');
    const isDark = darkMediaQuery.matches;
    if (labelEl) {
      labelEl.textContent = 'Sistem';
    }
    if (sysBtn) {
      sysBtn.title = `Sistem temasını takip et (Şu an: ${isDark ? 'Koyu' : 'Açık'})`;
    }
  }

  function applyTheme(mode, persist = false) {
    const normalized = mode === 'light' || mode === 'dark' ? mode : 'system';
    const meta = document.querySelector('meta[name="color-scheme"]');

    if (normalized === 'system') {
      if (meta) meta.content = 'light dark';
      document.documentElement.removeAttribute('data-theme');
      document.documentElement.style.colorScheme = 'light dark';
      if (persist) {
        try {
          localStorage.removeItem('color-scheme');
        } catch {}
      }
    } else {
      if (meta) meta.content = normalized;
      document.documentElement.dataset.theme = normalized;
      document.documentElement.style.colorScheme = normalized;
      if (persist) {
        try {
          localStorage.setItem('color-scheme', normalized);
        } catch {}
      }
    }

    $$('.theme-btn').forEach((btn) => {
      const active = btn.dataset.themeValue === normalized;
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });

    updateSystemThemeLabel();
    // Açık modal grafiği varsa yeni tema renkleriyle yeniden çiz
    if (state.activeModalChartData && $('#product-modal')?.open) {
      window.requestAnimationFrame(() => priceChart.render(state.activeModalChartData));
    }
  }

  function initTheme() {
    applyTheme(getStoredTheme(), false);

    $$('.theme-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        applyTheme(btn.dataset.themeValue, true);
      });
    });

    // Sistem tercihi değiştiğinde grafiği ve etiketi güncelle (kayıtlı tercihi ASLA silme!)
    darkMediaQuery.addEventListener('change', () => {
      updateSystemThemeLabel();
      if (state.activeModalChartData && $('#product-modal')?.open) {
        window.requestAnimationFrame(() => priceChart.render(state.activeModalChartData));
      }
    });

    // Başka sekmeden tema değişirse senkronize et
    window.addEventListener('storage', (event) => {
      if (event.key === 'color-scheme') {
        applyTheme(getStoredTheme(), false);
      }
    });
  }

  /* ==========================================================================
     Yerel <dialog> Yönetimi & closedby="any" Fallback'i
     ========================================================================== */
  function initDialogs() {
    const dialogs = $$('dialog');

    // Kapatma butonları
    $$('[data-close-dialog]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const dialog = document.getElementById(btn.dataset.closeDialog);
        if (dialog?.open) dialog.close();
      });
    });

    // Close olayında returnValue temizliği (dialog rehberi)
    for (const dialog of dialogs) {
      dialog.addEventListener('close', () => {
        if (dialog.id === 'confirm-modal') {
          const confirmed = dialog.returnValue === 'confirm';
          const cb = state.confirmCallback;
          state.confirmCallback = null;
          dialog.returnValue = '';
          if (confirmed && typeof cb === 'function') {
            cb();
          }
          return;
        }
        if (dialog.id === 'product-modal') {
          state.activeModalProductId = null;
          state.activeModalChartData = null;
          priceChart.hideTooltip();
        }
        dialog.returnValue = '';
      });
    }

    // closedBy desteklemeyen tarayıcılar için light-dismiss fallback'i (pointerdown + pointerup)
    if (!('closedBy' in HTMLDialogElement.prototype)) {
      const isOutside = (e, dialog) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };

      for (const dialog of $$('dialog[closedby="any"]')) {
        let pressedOutside = false;
        dialog.addEventListener('pointerdown', (e) => {
          pressedOutside = isOutside(e, dialog);
        });
        dialog.addEventListener('pointerup', (e) => {
          if (pressedOutside && isOutside(e, dialog)) {
            dialog.close();
          }
          pressedOutside = false;
        });
      }
    }
  }

  function openConfirmDialog(title, message, okLabel, onConfirm) {
    const dialog = $('#confirm-modal');
    if (!dialog) return;
    $('#confirm-modal-title').textContent = title;
    $('#confirm-modal-message').textContent = message;
    $('#confirm-modal-ok-btn').textContent = okLabel || 'Evet, Sil';
    state.confirmCallback = onConfirm;
    dialog.showModal();
  }

  /* ==========================================================================
     Erişilebilir Sekmeler (tabs rehberi + beforematch)
     ========================================================================== */
  function selectTab(tabId, { focusTab = false, scrollToSection = false } = {}) {
    const tabs = $$('[role="tab"]');
    const panels = $$('[role="tabpanel"]');
    const selectedTab = document.getElementById(tabId);
    if (!selectedTab) return;

    state.activeTab = tabId;

    for (const tab of tabs) {
      const isSelected = tab === selectedTab;
      tab.setAttribute('aria-selected', isSelected ? 'true' : 'false');
      tab.toggleAttribute('focusgroupstart', isSelected);
      tab.tabIndex = isSelected ? 0 : -1;
    }

    for (const panel of panels) {
      const isMatch = panel.getAttribute('aria-labelledby') === tabId;
      if (isMatch) {
        panel.removeAttribute('hidden');
      } else {
        panel.setAttribute('hidden', 'until-found');
      }
    }

    selectedTab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    if (focusTab) selectedTab.focus();
    if (scrollToSection) {
      $('.workspace-tabs')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  function initTabs() {
    const tablist = $('[role="tablist"]');
    const tabs = $$('[role="tab"]');
    const panels = $$('[role="tabpanel"]');

    tabs.forEach((tab) => {
      tab.addEventListener('click', () => selectTab(tab.id));
    });

    if (tablist) {
      tablist.addEventListener('keydown', (e) => {
        const currentIndex = tabs.indexOf(document.activeElement);
        if (currentIndex === -1) return;
        let nextIndex = null;
        if (e.key === 'ArrowRight') nextIndex = (currentIndex + 1) % tabs.length;
        else if (e.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
        else if (e.key === 'Home') nextIndex = 0;
        else if (e.key === 'End') nextIndex = tabs.length - 1;
        if (nextIndex !== null) {
          e.preventDefault();
          selectTab(tabs[nextIndex].id, { focusTab: true });
        }
      });
    }

    // Tarayıcı Sayfada Bul (Ctrl+F) gizli sekme içinde eşleşme bulursa otomatik geçiş yap
    panels.forEach((panel) => {
      panel.addEventListener('beforematch', () => {
        const targetTabId = panel.getAttribute('aria-labelledby');
        if (targetTabId) selectTab(targetTabId);
      });
    });

    // KPI kartlarından sekme geçişi
    $$('[data-goto-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        selectTab(btn.dataset.gotoTab, { scrollToSection: true });
      });
    });
  }

  /* ==========================================================================
     Etkileşim Sonrası Form Doğrulama (validate-input-after-interaction rehberi)
     ========================================================================== */
  const FormValidation = (() => {
    const dirtyState = new WeakMap();
    const flagged = new WeakSet();
    const announced = new WeakSet();
    let announceTimer = null;
    let announcedField = null;

    const supportsUserInvalid = typeof CSS !== 'undefined' && CSS.supports?.('selector(:user-invalid)');

    function linkError(el, shown) {
      const errorId = el.dataset?.error;
      if (!errorId) return;
      const ids = (el.getAttribute('aria-describedby') || '')
        .split(/\s+/)
        .filter((id) => id && id !== errorId);
      if (shown) ids.push(errorId);
      if (ids.length) el.setAttribute('aria-describedby', ids.join(' '));
      else el.removeAttribute('aria-describedby');
    }

    function spokenText(node) {
      const copy = node.cloneNode(true);
      copy.querySelectorAll('[aria-hidden="true"]').forEach((n) => n.remove());
      copy.querySelectorAll('[role="img"][aria-label]').forEach((n) => {
        n.replaceWith(`${n.getAttribute('aria-label')}: `);
      });
      return copy.textContent.replace(/\s+/g, ' ').trim();
    }

    function announceError(el) {
      const announcer = $('#form-error-announcer');
      const errorEl = el.dataset?.error ? document.getElementById(el.dataset.error) : null;
      if (!announcer || !errorEl) return;
      const label = el.labels?.[0] ? `${spokenText(el.labels[0])}: ` : '';
      window.clearTimeout(announceTimer);
      announcer.textContent = '';
      announcedField = el;
      announceTimer = window.setTimeout(() => {
        announcer.textContent = label + spokenText(errorEl);
      }, 500);
    }

    function applyCustomConstraints(el) {
      if (el.id === 'quick-url') {
        const val = el.value.trim();
        if (!val) {
          el.setCustomValidity('');
        } else {
          const ok = /^https?:\/\/(www\.|m\.)?(amazon\.com\.tr|a\.co|amzn\.(eu|to|asia|com|in))\//i.test(val);
          el.setCustomValidity(
            ok ? '' : 'Lütfen geçerli bir Amazon.com.tr ürün bağlantısı girin.'
          );
        }
      } else if (el.id === 'rule-max-price' || el.id === 'rule-min-price') {
        const minEl = $('#rule-min-price');
        const maxEl = $('#rule-max-price');
        if (minEl && maxEl) {
          const minVal = toNumber(minEl.value);
          const maxVal = toNumber(maxEl.value);
          if (minVal !== null && maxVal !== null && maxVal > 0 && maxVal < minVal) {
            maxEl.setCustomValidity('Max fiyat, min fiyattan küçük olamaz.');
          } else {
            maxEl.setCustomValidity('');
          }
        }
      }
    }

    function syncAriaNative(el, announce = false) {
      if (!el?.matches?.('input, select, textarea')) return;
      applyCustomConstraints(el);
      let isInvalid = false;
      try {
        isInvalid = el.matches(':user-invalid');
      } catch {
        isInvalid = false;
      }

      if (isInvalid) {
        if (announce && !announced.has(el)) {
          announceError(el);
          announced.add(el);
        }
        el.setAttribute('aria-invalid', 'true');
        linkError(el, true);
        flagged.add(el);
      } else if (flagged.has(el) || el.getAttribute('aria-invalid') !== 'true') {
        el.setAttribute('aria-invalid', 'false');
        linkError(el, false);
        flagged.delete(el);
        announced.delete(el);
        if (announcedField === el) {
          window.clearTimeout(announceTimer);
          const announcer = $('#form-error-announcer');
          if (announcer) announcer.textContent = '';
        }
      }
    }

    function updateFallbackState(el, announce = false) {
      applyCustomConstraints(el);
      const isValid = el.validity.valid;
      el.classList.toggle('user-invalid-fallback', !isValid);
      el.classList.toggle('user-valid-fallback', isValid && Boolean(el.value));
      el.setAttribute('aria-invalid', isValid ? 'false' : 'true');
      linkError(el, !isValid);
      if (!isValid && announce && !announced.has(el)) {
        announceError(el);
        announced.add(el);
      } else if (isValid) {
        announced.delete(el);
      }
    }

    function resetFormState(form) {
      if (!form) return;
      for (const control of Array.from(form.elements || [])) {
        if (!control.matches?.('input, select, textarea')) continue;
        control.setCustomValidity('');
        dirtyState.delete(control);
        flagged.delete(control);
        announced.delete(control);
        control.classList.remove('user-invalid-fallback', 'user-valid-fallback');
        control.setAttribute('aria-invalid', 'false');
        linkError(control, false);
      }
    }

    function init() {
      // Başlangıçta tüm alanları aria-invalid="false" yap (Safari/Firefox boş required hatasını önler)
      $$('form input, form select, form textarea').forEach((el) => {
        el.setAttribute('aria-invalid', 'false');
      });

      if (supportsUserInvalid) {
        document.addEventListener('blur', (e) => syncAriaNative(e.target, true), true);
        document.addEventListener('input', (e) => {
          if (e.target?.matches?.('input, select, textarea')) {
            applyCustomConstraints(e.target);
            if (e.target.hasAttribute('aria-invalid')) syncAriaNative(e.target, false);
          }
        });
        document.addEventListener('change', (e) => syncAriaNative(e.target, true), true);
        document.addEventListener(
          'invalid',
          (e) => {
            announced.add(e.target);
            syncAriaNative(e.target, false);
          },
          true
        );
        document.addEventListener(
          'reset',
          (e) => {
            window.setTimeout(() => resetFormState(e.target));
          },
          true
        );
      } else {
        // :user-invalid desteklemeyen tarayıcılar için WeakMap fallback
        const handleFallback = (event) => {
          const input = event.target;
          if (event.type === 'reset') {
            resetFormState(input);
            return;
          }
          if (!input?.checkValidity) return;
          if (event.type === 'invalid') {
            dirtyState.set(input, { hasInteracted: true, hasBlurred: true });
            announced.add(input);
            updateFallbackState(input, false);
            return;
          }
          if (event.type === 'input' || event.type === 'change') {
            const st = dirtyState.get(input) || { hasInteracted: false, hasBlurred: false };
            st.hasInteracted = true;
            dirtyState.set(input, st);
            if (st.hasBlurred) updateFallbackState(input, event.type === 'change');
          } else if (event.type === 'blur') {
            const st = dirtyState.get(input) || { hasInteracted: false, hasBlurred: false };
            st.hasBlurred = true;
            dirtyState.set(input, st);
            if (st.hasInteracted) updateFallbackState(input, true);
          }
        };

        document.addEventListener('blur', handleFallback, true);
        document.addEventListener('input', handleFallback);
        document.addEventListener('change', handleFallback);
        document.addEventListener('invalid', handleFallback, true);
        document.addEventListener('reset', handleFallback, true);
      }
    }

    function validateForm(form) {
      for (const el of Array.from(form.elements || [])) {
        if (el.matches?.('input, select, textarea')) {
          applyCustomConstraints(el);
        }
      }
      if (!form.checkValidity()) {
        // İlk geçersiz alana odaklan ve tüm hataları işaretle
        const firstInvalid = form.querySelector(':invalid');
        for (const el of Array.from(form.elements || [])) {
          if (el.matches?.('input, select, textarea') && !el.validity.valid) {
            if (!supportsUserInvalid) {
              dirtyState.set(el, { hasInteracted: true, hasBlurred: true });
              updateFallbackState(el, false);
            } else {
              el.classList.add('user-invalid-fallback');
              el.setAttribute('aria-invalid', 'true');
              linkError(el, true);
              flagged.add(el);
            }
          }
        }
        if (firstInvalid) firstInvalid.focus();
        return false;
      }
      return true;
    }

    return { init, validateForm, resetFormState, applyCustomConstraints };
  })();

  /* ==========================================================================
     Sıralanabilir Tablo (sortable-table rehberi — mevcut <tr>'leri taşı!)
     ========================================================================== */
  function reorderRowsInTbody(tbody, orderedRows) {
    for (const row of orderedRows) {
      if (typeof tbody.moveBefore === 'function') {
        tbody.moveBefore(row, null);
      } else {
        tbody.appendChild(row);
      }
    }
  }

  function sortTableByColumn(table, th, forcedDirection = null, { silent = false } = {}) {
    if (!table || !th) return;
    const tbody = table.tBodies[0];
    if (!tbody) return;

    const dataRows = Array.from(tbody.rows).filter((r) => !r.classList.contains('empty-row'));
    const direction =
      forcedDirection || (th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending');

    for (const header of Array.from(table.tHead.rows[0].cells)) {
      header.removeAttribute('aria-sort');
    }
    th.setAttribute('aria-sort', direction);

    state.sort = { colIndex: th.cellIndex, direction };

    const mobileSelect = $('#mobile-sort-select');
    if (mobileSelect) {
      const candidate = `${th.cellIndex}:${direction}`;
      if (Array.from(mobileSelect.options).some((o) => o.value === candidate)) {
        mobileSelect.value = candidate;
      }
    }

    if (dataRows.length <= 1) return;

    const index = th.cellIndex;
    const type = th.dataset.type || 'text';
    const factor = direction === 'ascending' ? 1 : -1;

    // Karşılaştırma öncesi her satırın ham değerini bir kez oku
    const keyed = dataRows.map((row) => {
      const cell = row.cells[index];
      const raw = cell?.dataset?.value ?? cell?.textContent?.trim() ?? '';
      const numVal = type === 'number' ? Number(raw) : null;
      return {
        row,
        val: type === 'number' ? (Number.isFinite(numVal) ? numVal : null) : String(raw),
      };
    });

    keyed.sort((a, b) => {
      if (type === 'number') {
        if (a.val === null && b.val === null) return 0;
        if (a.val === null) return 1;
        if (b.val === null) return -1;
        return factor * (a.val - b.val);
      }
      return factor * trCollator.compare(a.val, b.val);
    });

    const orderedRows = keyed.map((k) => k.row);
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const canTransition =
      typeof table.startViewTransition === 'function' && orderedRows.length <= 100 && !reducedMotion && !silent;

    if (canTransition) {
      table.startViewTransition(() => reorderRowsInTbody(tbody, orderedRows));
    } else {
      reorderRowsInTbody(tbody, orderedRows);
    }

    if (!silent) {
      const statusEl = $('#table-sort-status');
      const colName = th.querySelector('.sort-btn span')?.textContent?.trim() || th.textContent.trim();
      const dirLabel = direction === 'ascending' ? 'artan' : 'azalan';
      if (statusEl) {
        statusEl.textContent = `${colName} sütununa göre ${dirLabel} sıralandı, ${orderedRows.length} ürün`;
      }
    }
  }

  function initSortableTable() {
    const table = $('#products-table');
    if (!table) return;

    if ('commandForElement' in HTMLButtonElement.prototype) {
      table.addEventListener('command', (event) => {
        if (event.command !== '--sort') return;
        const th = event.source?.closest('th');
        if (th) sortTableByColumn(table, th);
      });
    } else {
      table.tHead?.addEventListener('click', (event) => {
        const btn = event.target.closest('button.sort-btn');
        if (!btn) return;
        const th = btn.closest('th');
        if (th) sortTableByColumn(table, th);
      });
    }

    const mobileSelect = $('#mobile-sort-select');
    if (mobileSelect) {
      mobileSelect.addEventListener('change', () => {
        if (!mobileSelect.value) return;
        const [idxStr, dir] = mobileSelect.value.split(':');
        const th = table.tHead?.rows[0]?.cells[Number(idxStr)];
        if (th) sortTableByColumn(table, th, dir);
      });
    }
  }

  /* ==========================================================================
     Etiket & Rozet Sınıflandırmaları (Fırsat Puanı, Satıcı, Eleme, Alarm)
     ========================================================================== */
  function classifyVerdict(score, rawVerdict, hasPrice = true) {
    const s = toNumber(score);
    const v = String(rawVerdict || '').trim();
    const vLower = v.toLocaleLowerCase('tr-TR');

    if (/bekliyor/.test(vLower) || !hasPrice) {
      return { label: '⏳ Bekliyor', badgeClass: 'verdict-normal', scoreClass: 'score-normal', bannerClass: '' };
    }
    if (/stokta yok|tükendi|tukendi/.test(vLower)) {
      return { label: '⚪ Stokta Yok', badgeClass: 'verdict-normal', scoreClass: 'score-normal', bannerClass: '' };
    }
    if (/soğuma|soguma/.test(vLower)) {
      return { label: '⏳ 24 Saat Soğuma', badgeClass: 'verdict-good', scoreClass: 'score-good', bannerClass: '' };
    }
    if (/acil|fiyat_hatasi|hatası|hatasi|süper|super|mükemmel|mukemmel/.test(vLower) || (s !== null && s >= 90)) {
      return { label: '🚨 Acil Fırsat', badgeClass: 'verdict-urgent', scoreClass: 'score-urgent', bannerClass: 'verdict-banner-urgent' };
    }
    if (/cok_iyi|çok iyi|harika|gercek_firsat|gerçek piyasa|gerçek fırsat|sıcak|sicak|tarihi dip|hedef fiyat/.test(vLower) || (s !== null && s >= 75)) {
      return { label: '🔥 Çok İyi', badgeClass: 'verdict-hot', scoreClass: 'score-hot', bannerClass: 'verdict-banner-hot' };
    }
    if (/iyi|depo/.test(vLower) || (s !== null && s >= 60)) {
      return { label: '✅ İyi Fiyat', badgeClass: 'verdict-good', scoreClass: 'score-good', bannerClass: '' };
    }
    if (/pahali|pahalı|sahte|kötü|kotu|ret|elendi/.test(vLower) || (s !== null && s < 40 && !/ufak|yetersiz|veri|telefon/.test(vLower))) {
      return { label: '❌ Pahalı', badgeClass: 'verdict-expensive', scoreClass: 'score-expensive', bannerClass: 'verdict-banner-expensive' };
    }
    return { label: '➖ Normal', badgeClass: 'verdict-normal', scoreClass: 'score-normal', bannerClass: '' };
  }

  function classifySeller(seller, conditionLabel) {
    const s = String(seller || '').trim();
    const c = String(conditionLabel || '').trim();
    const combined = `${s} ${c}`;

    if (/depo|warehouse|ikinci el|kullanılmış|yenilenmiş/i.test(combined)) {
      return { label: s || 'Amazon Depo', cls: 'seller-depo', icon: '📦' };
    }
    if (/amazon\.com\.tr|amazon türkiye|amazon tr/i.test(s)) {
      return { label: s, cls: 'seller-amazon', icon: '🛡️' };
    }
    if (/vatan|mediamarkt|teknosa|hepsiburada|migros|d&r|itopya|gaming\.gen|apple|samsung|sony|dyson|bosch|siemens|philips|arçelik|beko|lg|asus|msi|lenovo/i.test(s)) {
      return { label: s, cls: 'seller-trusted', icon: '✓' };
    }
    return { label: s || 'Bilinmiyor', cls: 'seller-third', icon: '🏪' };
  }

  function classifyRejectedBucket(item) {
    const code = String(item.reason_code || '').toUpperCase();
    if (code === 'FAKE_DISCOUNT_ABOVE_MARKET') {
      return { bucket: 'overpriced', label: 'Piyasadan Pahalı', cls: 'tag-danger' };
    }
    if (code === 'SMALL_FLUCTUATION' || code === 'THRESHOLD_NOT_MET') {
      return { bucket: 'minor_drop', label: 'Ufak Oynama (50–300 TL)', cls: 'tag-neutral' };
    }
    if (code.includes('CATEGORY') || code.includes('ACCESSORY') || code.includes('EXCLUDE') || code.includes('FORBIDDEN') || code.includes('MUST_INCLUDE')) {
      return { bucket: 'wrong_category', label: 'Yanlış Kategori / Oyun / Kol', cls: 'tag-warning' };
    }
    if (code === 'PHONE_THRESHOLD_NOT_MET') {
      return { bucket: 'phone_threshold', label: 'Telefon Eşiği Altı', cls: 'tag-violet' };
    }
    if (code === 'COOLDOWN_24H') {
      return { bucket: 'cooldown', label: '24 Saat Soğuma', cls: 'tag-info' };
    }

    const text = `${item.reason_code || ''} ${item.reason_detail || ''}`.toLocaleLowerCase('tr-TR');
    if (/phone|telefon|cep_telefonu|50\.?000|50k/.test(text)) {
      return { bucket: 'phone_threshold', label: 'Telefon Eşiği Altı', cls: 'tag-violet' };
    }
    if (/cooldown|soğuma|soguma|24\s*saat|tekrar|duplicate/.test(text)) {
      return { bucket: 'cooldown', label: '24 Saat Soğuma', cls: 'tag-info' };
    }
    if (/category|kategori|oyun|kol|kılıf|kilif|aksesuar|exclude|forbidden|yasak|wrong|yanlış|yanlis|alakasız|alakasiz|mismatch/.test(text)) {
      return { bucket: 'wrong_category', label: 'Yanlış Kategori / Oyun / Kol', cls: 'tag-warning' };
    }
    if (/overpriced|market|piyasa|pahalı|pahali|akakce|akakçe|daha ucuz|rakip|above/.test(text)) {
      return { bucket: 'overpriced', label: 'Piyasadan Pahalı', cls: 'tag-danger' };
    }
    if (/minor|small|ufak|oynama|50|300|min_discount|yetersiz|düşük indirim|dusuk|eşik|esik|threshold/.test(text)) {
      return { bucket: 'minor_drop', label: 'Ufak Oynama (50–300 TL)', cls: 'tag-neutral' };
    }
    return {
      bucket: 'other',
      label: item.reason_code ? String(item.reason_code) : 'Filtreye Takıldı',
      cls: 'tag-neutral',
    };
  }

  function classifyAlertType(rawType) {
    const t = String(rawType || '').toLocaleLowerCase('tr-TR');
    if (/acil|urgent|hata|error|glitch|price_error/.test(t)) {
      return { label: '🚨 Acil Fiyat Hatası', cls: 'tag-danger' };
    }
    if (/hedef|target/.test(t)) {
      return { label: '🎯 Hedef Fiyat', cls: 'tag-info' };
    }
    if (/depo|warehouse|ikinci/.test(t)) {
      return { label: '📦 Amazon Depo', cls: 'tag-violet' };
    }
    if (/fırsat|firsat|deal|gerçek|gercek|drop|indirim/.test(t)) {
      return { label: '🔥 Gerçek Fırsat', cls: 'tag-success' };
    }
    return { label: rawType ? `🔔 ${rawType}` : '🔔 Bildirim', cls: 'tag-neutral' };
  }

  function getMarketReference(product) {
    const compPrice = toNumber(product.akakce_competitor_min_price);
    const minPrice = toNumber(product.akakce_min_price);
    if (compPrice !== null && compPrice > 0) {
      return {
        price: compPrice,
        store: product.akakce_competitor_min_store || product.akakce_min_store || 'Türkiye Rakip',
        isCompetitor: true,
      };
    }
    if (minPrice !== null && minPrice > 0) {
      return {
        price: minPrice,
        store: product.akakce_min_store || 'Akakçe En Ucuz',
        isCompetitor: false,
      };
    }
    return { price: null, store: null, isCompetitor: false };
  }

  function isDepoProduct(p) {
    const combined = `${p.source_type || ''} ${p.current_seller || ''} ${p.condition_label || ''} ${p.category_tag || ''}`;
    return /depo|warehouse|ikinci el|kullanılmış/i.test(combined);
  }

  function isManualProduct(p) {
    const src = String(p.source_type || '').toLowerCase();
    if (src === 'search' || src === 'depo' || src.includes('discover') || src.includes('rule')) return false;
    return src === 'manual' || src === 'telegram' || !p.rule_id;
  }

  function stripHtmlToPlainText(raw) {
    if (!raw) return '';
    return String(raw)
      .replace(/<br\s*\/?>/gi, ' · ')
      .replace(/<\/(?:p|div|li|tr)>/gi, ' ')
      .replace(/<[^>]+>/g, '')
      .replace(/&nbsp;/gi, ' ')
      .replace(/&lt;/gi, '<')
      .replace(/&gt;/gi, '>')
      .replace(/&quot;/gi, '"')
      .replace(/&#(?:39|x27);|&apos;/gi, "'")
      .replace(/&amp;/gi, '&')
      .replace(/\s+/g, ' ')
      .trim();
  }

  /* ==========================================================================
     Üst Durum Çubuğu & KPI Kartları Güncelleme
     ========================================================================== */
  function renderStatus(status) {
    if (!status) return;
    state.status = status;

    const botUser = status.telegram_bot_username
      ? (status.telegram_bot_username.startsWith('@') ? status.telegram_bot_username : `@${status.telegram_bot_username}`)
      : '@AliAmazonTakip_bot';
    const groupName = status.telegram_group_name || 'Amazon İndirim Gravity';

    $('#telegram-bot-username').textContent = botUser;
    $('#telegram-group-name').textContent = groupName;
    $('#tg-card-bot').textContent = botUser;
    $('#tg-card-group').textContent = groupName;
    $('#tg-card-chatid').textContent = status.telegram_chat_id ? String(status.telegram_chat_id) : '—';

    // Canlı durum rozeti
    const pill = $('#bot-status-pill');
    const statusText = $('#bot-status-text');
    if (status.is_scanning) {
      pill.dataset.state = 'scanning';
      statusText.textContent = 'Taranıyor...';
    } else if (status.is_muted) {
      pill.dataset.state = 'muted';
      statusText.textContent = 'Susturuldu';
    } else if (status.bot_running === false) {
      pill.dataset.state = 'offline';
      statusText.textContent = 'Durduruldu';
    } else {
      pill.dataset.state = 'active';
      statusText.textContent = 'Aktif • İzliyor';
    }

    // Şimdi Tara butonu
    const scanBtn = $('#btn-scan-now');
    const scanIcon = scanBtn?.querySelector('.scan-icon');
    const scanLabel = $('#btn-scan-label');
    if (scanBtn) {
      scanBtn.disabled = Boolean(status.is_scanning);
      scanIcon?.classList.toggle('is-spinning', Boolean(status.is_scanning));
      if (scanLabel) {
        scanLabel.textContent = status.is_scanning ? 'Taranıyor...' : 'Şimdi Tara';
      }
    }

    // Sustur / Devam Et butonu
    const muteBtn = $('#btn-toggle-mute');
    const muteLabel = $('#btn-mute-label');
    const bellIcon = $('#mute-icon-bell');
    const offIcon = $('#mute-icon-off');
    if (muteBtn) {
      const muted = Boolean(status.is_muted);
      muteBtn.setAttribute('aria-pressed', muted ? 'true' : 'false');
      if (muteLabel) muteLabel.textContent = muted ? 'Devam Et' : 'Sustur';
      if (bellIcon) bellIcon.hidden = muted;
      if (offIcon) offIcon.hidden = !muted;
    }

    // Tarama aralığı seçici
    const intervalSelect = $('#scan-interval-select');
    if (intervalSelect && status.scan_interval_seconds) {
      const valStr = String(status.scan_interval_seconds);
      if (Array.from(intervalSelect.options).some((opt) => opt.value === valStr)) {
        intervalSelect.value = valStr;
      }
    }

    // KPI Kartları
    $('#kpi-products-count').textContent = String(status.active_products_count ?? state.products.length);
    $('#kpi-rules-count').textContent = String(status.active_rules_count ?? state.rules.filter((r) => r.is_active).length);

    const lastScanTime = status.last_scan_finished_at || status.last_scan_started_at;
    $('#kpi-last-scan-time').textContent = status.is_scanning
      ? 'Tarama sürüyor...'
      : (lastScanTime ? formatRelativeTime(lastScanTime) : 'Henüz yapılmadı');
    const summaryText = status.last_scan_summary
      ? `${status.last_scan_summary} (${status.total_scans ?? 0}. tarama)`
      : `Toplam ${status.total_scans ?? 0} tarama • ${lastScanTime ? formatDateTime(lastScanTime) : 'Hazır'}`;
    $('#kpi-last-scan-summary').textContent = summaryText;
    $('#kpi-last-scan-summary').title = summaryText;

    const rejectedCount = status.rejected_fake_count ?? status.rejected_total_count ?? state.rejected.length;
    $('#kpi-rejected-count').textContent = String(rejectedCount);
    if (status.rejected_total_count !== undefined && status.rejected_total_count !== rejectedCount) {
      $('#kpi-rejected-foot').textContent = `Toplam ${status.rejected_total_count} eleme • Detay için tıklayın →`;
    }

    $('#kpi-alerts-24h').textContent = String(status.alerts_24h_count ?? 0);
    $('#kpi-alerts-total').textContent = String(status.alerts_total_count ?? state.notifications.length);
  }

  /* ==========================================================================
     Sekme 1: Takip Edilen Ürünler Tablosu
     ========================================================================== */
  function buildProductRowHtml(p) {
    const amazonPrice = toPositivePrice(p.current_amazon_price);
    const origPrice = toPositivePrice(p.amazon_orig_price);
    const market = getMarketReference(p);
    const lowestPrice = toPositivePrice(p.lowest_seen_price);
    const targetPrice = toPositivePrice(p.target_price);
    const score = toNumber(p.deal_score);
    const verdict = classifyVerdict(score, p.deal_verdict, amazonPrice !== null);
    const sellerInfo = classifySeller(p.current_seller, p.condition_label);
    const productUrl = safeUrl(p.url) || (p.asin ? `https://www.amazon.com.tr/dp/${encodeURIComponent(p.asin)}` : '');
    const akakceUrl = safeUrl(p.akakce_url);
    const imgUrl = safeUrl(p.image_url);
    const title = p.name || p.asin || 'İsimsiz Ürün';
    const inStock = p.in_stock !== false && p.in_stock !== 0;

    // Amazon vs Türkiye En Ucuz (Akakçe) farkı
    let diffHtml = '<span class="price-sub">Kıyaslama bekleniyor</span>';
    if (amazonPrice !== null && market.price !== null && market.price > 0) {
      const diffTL = amazonPrice - market.price;
      const diffPct = (diffTL / market.price) * 100;
      const pctStr = Math.abs(diffPct).toFixed(1).replace(/\.0$/, '');
      if (diffTL < -1) {
        diffHtml = `<span class="diff-badge diff-cheaper">-%${pctStr} (-${escapeHtml(formatTLCompact(Math.abs(diffTL)))})</span>`;
      } else if (diffTL > 1) {
        diffHtml = `<span class="diff-badge diff-expensive">+%${pctStr} (+${escapeHtml(formatTLCompact(diffTL))}) Pahalı</span>`;
      } else {
        diffHtml = `<span class="diff-badge diff-equal">Piyasa ile eşit</span>`;
      }
    }

    const isTargetHit = amazonPrice !== null && targetPrice !== null && amazonPrice <= targetPrice;
    const isAtLowest = amazonPrice !== null && lowestPrice !== null && amazonPrice <= lowestPrice + 0.01;
    const isDepo = isDepoProduct(p);
    const isManual = isManualProduct(p);

    const scorePct = score !== null ? Math.max(0, Math.min(100, Math.round(score))) : 0;

    return `
      <th scope="row" data-value="${escapeHtml(title)}">
        <div class="product-cell">
          <div class="product-thumb">
            ${
              imgUrl
                ? `<img src="${escapeHtml(imgUrl)}" alt="" loading="lazy" onerror="this.hidden=true;this.nextElementSibling.hidden=false;"><span class="product-thumb-fallback" hidden aria-hidden="true">📦</span>`
                : `<span class="product-thumb-fallback" aria-hidden="true">📦</span>`
            }
          </div>
          <div class="product-info">
            <button type="button" class="product-title-btn" data-open-modal="${escapeHtml(p.id)}" title="${escapeHtml(title)}">
              ${escapeHtml(title)}
            </button>
            <div class="product-meta-line">
              ${p.asin ? `<span class="asin-code">${escapeHtml(p.asin)}</span>` : ''}
              ${p.category_tag ? `<span class="tag-badge tag-neutral">${escapeHtml(p.category_tag)}</span>` : ''}
              ${isDepo ? `<span class="tag-badge tag-violet">Amazon Depo</span>` : isManual ? `<span class="tag-badge tag-info">Manuel</span>` : `<span class="tag-badge tag-brand">Keşif</span>`}
              ${productUrl ? `<a class="mini-link" href="${escapeHtml(productUrl)}" target="_blank" rel="noopener noreferrer" data-stop-row-click>Amazon ↗</a>` : ''}
            </div>
          </div>
        </div>
      </th>

      <td data-value="${amazonPrice !== null ? amazonPrice : ''}">
        <div class="price-stack">
          <span class="price-main">${escapeHtml(formatTL(amazonPrice))}</span>
          ${origPrice !== null && amazonPrice !== null && origPrice > amazonPrice ? `<span class="price-orig">${escapeHtml(formatTL(origPrice))}</span>` : ''}
          <span class="tag-badge ${inStock ? 'tag-success' : 'tag-danger'}">${inStock ? 'Stokta' : 'Tükendi'}</span>
        </div>
      </td>

      <td data-value="${market.price !== null ? market.price : ''}">
        <div class="price-stack">
          <span class="price-main">${escapeHtml(formatTL(market.price))}</span>
          ${
            market.store
              ? `<span class="store-name-pill" title="${escapeHtml(market.store)}">
                  ${escapeHtml(market.store)}
                  ${akakceUrl ? `<a class="mini-link" href="${escapeHtml(akakceUrl)}" target="_blank" rel="noopener noreferrer" data-stop-row-click aria-label="Akakçe sayfasını aç">↗</a>` : ''}
                </span>`
              : ''
          }
          ${diffHtml}
        </div>
      </td>

      <td data-value="${lowestPrice !== null ? lowestPrice : ''}">
        <div class="price-stack">
          <span class="price-main">${escapeHtml(formatTL(lowestPrice))}</span>
          <span class="price-sub">${p.lowest_seen_at ? escapeHtml(formatShortDate(p.lowest_seen_at)) : 'İlk ölçüm'}</span>
          ${isAtLowest ? '<span class="tag-badge tag-success">En Dip!</span>' : ''}
        </div>
      </td>

      <td data-value="${targetPrice !== null ? targetPrice : ''}" data-cell-type="target">
        <div class="target-edit-wrap" data-stop-row-click>
          <div class="target-edit-group">
            <input
              type="number"
              class="target-price-input"
              min="0"
              step="1"
              inputmode="decimal"
              value="${targetPrice !== null ? escapeHtml(Math.round(targetPrice)) : ''}"
              data-product-id="${escapeHtml(p.id)}"
              data-saved-value="${targetPrice !== null ? escapeHtml(Math.round(targetPrice)) : ''}"
              placeholder="Hedef TL"
              aria-label="${escapeHtml(title)} için hedef fiyat (TL)"
            >
            <button
              type="button"
              class="target-save-btn"
              data-save-target="${escapeHtml(p.id)}"
              title="Hedef fiyatı kaydet"
              aria-label="Hedef fiyatı kaydet"
            >
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <polyline points="20 6 9 17 4 12"></polyline>
              </svg>
            </button>
          </div>
          ${isTargetHit ? '<span class="tag-badge tag-success">🎯 Hedef Tuttu!</span>' : ''}
        </div>
      </td>

      <td data-value="${escapeHtml(sellerInfo.label)}">
        <div class="price-stack">
          <span class="seller-badge ${sellerInfo.cls}" title="${escapeHtml(sellerInfo.label)}">
            <span aria-hidden="true">${sellerInfo.icon}</span>
            <span>${escapeHtml(sellerInfo.label)}</span>
          </span>
          ${p.condition_label && !/^yeni$/i.test(p.condition_label) ? `<span class="price-sub">${escapeHtml(p.condition_label)}</span>` : ''}
        </div>
      </td>

      <td data-value="${score !== null ? score : ''}" data-cell-type="score" title="${escapeHtml(p.deal_reason || '')}">
        <div class="score-cell ${verdict.scoreClass}">
          <div class="score-top-row">
            <span class="score-num">${score !== null ? `${Math.round(score)}/100` : '—'}</span>
            <span class="verdict-pill ${verdict.badgeClass}">${verdict.label}</span>
          </div>
          <div class="score-bar-track" aria-hidden="true">
            <div class="score-bar-fill" style="inline-size: ${scorePct}%;"></div>
          </div>
        </div>
      </td>

      <td>
        <div class="row-actions" data-stop-row-click>
          <button type="button" class="btn-icon-only" data-open-modal="${escapeHtml(p.id)}" title="Fiyat geçmişi grafiği ve Akakçe mağaza kıyaslaması" aria-label="Fiyat grafiğini aç">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline>
            </svg>
          </button>
          <button type="button" class="btn-icon-only" data-refresh-product="${escapeHtml(p.id)}" title="Bu ürünü şimdi yenile" aria-label="Ürünü yenile">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="23 4 23 10 17 10"></polyline>
              <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
            </svg>
          </button>
          <button type="button" class="btn-icon-only btn-icon-danger" data-delete-product="${escapeHtml(p.id)}" title="Takip listesinden sil" aria-label="Ürünü sil">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="3 6 5 6 21 6"></polyline>
              <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path>
              <path d="M10 11v6"></path>
              <path d="M14 11v6"></path>
              <path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"></path>
            </svg>
          </button>
        </div>
      </td>
    `;
  }

  function getFilteredProducts() {
    const q = state.productSearch.trim().toLocaleLowerCase('tr-TR');
    return state.products.filter((p) => {
      if (state.productFilter === 'manual' && !isManualProduct(p)) return false;
      if (state.productFilter === 'discovered' && isManualProduct(p)) return false;
      if (state.productFilter === 'depo' && !isDepoProduct(p)) return false;
      if (state.productFilter === 'deals' && (toNumber(p.deal_score) ?? 0) < 70) return false;

      if (q) {
        const hay = [
          p.name,
          p.asin,
          p.category_tag,
          p.current_seller,
          p.akakce_min_store,
          p.akakce_competitor_min_store,
          p.deal_verdict,
          p.condition_label,
        ]
          .filter(Boolean)
          .join(' ')
          .toLocaleLowerCase('tr-TR');
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function renderProductsTable() {
    const tbody = $('#products-tbody');
    const table = $('#products-table');
    if (!tbody || !table) return;

    const filtered = getFilteredProducts();
    $('#tab-count-products').textContent = String(state.products.length);
    $('#products-showing-info').textContent =
      filtered.length === state.products.length
        ? `Toplam ${state.products.length} takip edilen ürün gösteriliyor.`
        : `${state.products.length} üründen ${filtered.length} tanesi filtreye uyuyor.`;

    if (filtered.length === 0) {
      tbody.innerHTML = `
        <tr class="empty-row">
          <td colspan="8">
            <div class="empty-state">
              <span class="empty-state-icon" aria-hidden="true">🔎</span>
              <strong>${state.products.length === 0 ? 'Henüz takip edilen ürün yok.' : 'Arama veya filtre kriterlerine uyan ürün bulunamadı.'}</strong>
              <span class="muted-text">${state.products.length === 0 ? 'Yukarıdaki kutuya bir Amazon.com.tr ürün linki yapıştırarak hemen başlayabilirsiniz.' : 'Filtreleri temizleyip tekrar deneyin.'}</span>
            </div>
          </td>
        </tr>
      `;
      return;
    }

    const fragment = document.createDocumentFragment();
    for (const p of filtered) {
      const tr = document.createElement('tr');
      tr.className = 'product-row';
      tr.dataset.productId = String(p.id);
      const amazonPrice = toPositivePrice(p.current_amazon_price);
      const targetPrice = toPositivePrice(p.target_price);
      if (amazonPrice !== null && targetPrice !== null && amazonPrice <= targetPrice) {
        tr.dataset.targetHit = 'true';
      }
      tr.innerHTML = buildProductRowHtml(p);
      fragment.appendChild(tr);
    }

    tbody.replaceChildren(fragment);

    // Aktif sıralama varsa mevcut <tr>'leri taşıyarak uygula
    if (state.sort.colIndex !== null) {
      const th = table.tHead?.rows[0]?.cells[state.sort.colIndex];
      if (th) sortTableByColumn(table, th, state.sort.direction, { silent: true });
    }
  }

  function updateProductRowInPlace(updatedProduct) {
    const idx = state.products.findIndex((p) => String(p.id) === String(updatedProduct.id));
    if (idx !== -1) state.products[idx] = updatedProduct;
    else state.products.unshift(updatedProduct);

    const row = $(`#products-tbody tr.product-row[data-product-id="${CSS.escape(String(updatedProduct.id))}"]`);
    if (!row) {
      renderProductsTable();
      return;
    }

    const amazonPrice = toPositivePrice(updatedProduct.current_amazon_price);
    const targetPrice = toPositivePrice(updatedProduct.target_price);
    if (amazonPrice !== null && targetPrice !== null && amazonPrice <= targetPrice) {
      row.dataset.targetHit = 'true';
    } else {
      delete row.dataset.targetHit;
    }

    row.innerHTML = buildProductRowHtml(updatedProduct);
  }

  async function saveInlineTargetPrice(productId, inputEl, saveBtn) {
    const key = String(productId);
    if (state.savingTargets.has(key)) return;

    const raw = inputEl.value.trim();
    const savedRaw = inputEl.dataset.savedValue ?? '';
    if (raw === savedRaw && !saveBtn?.classList.contains('is-dirty')) return;

    let targetPrice = 0;
    if (raw !== '') {
      const parsed = Number(raw);
      if (!Number.isFinite(parsed) || parsed < 0) {
        showToast('Hedef fiyat 0 veya üzeri geçerli bir sayı olmalıdır.', 'error');
        inputEl.value = savedRaw;
        return;
      }
      targetPrice = parsed;
    }

    state.savingTargets.add(key);
    if (saveBtn) saveBtn.disabled = true;

    try {
      const res = await apiFetch(`/api/products/${encodeURIComponent(productId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ target_price: targetPrice }),
      });

      const updated = res?.product;
      if (updated) {
        updateProductRowInPlace(updated);
      } else {
        inputEl.dataset.savedValue = targetPrice > 0 ? String(Math.round(targetPrice)) : '';
        const targetTd = inputEl.closest('td');
        if (targetTd) targetTd.dataset.value = targetPrice > 0 ? String(targetPrice) : '';
        saveBtn?.classList.remove('is-dirty');
      }

      showToast(
        targetPrice > 0
          ? `Hedef fiyat ${formatTL(targetPrice)} olarak güncellendi.`
          : 'Hedef fiyat temizlendi.',
        'success'
      );
    } catch (err) {
      showToast(`Hedef fiyat kaydedilemedi: ${err.message}`, 'error');
      inputEl.value = savedRaw;
    } finally {
      state.savingTargets.delete(key);
      if (saveBtn) saveBtn.disabled = false;
    }
  }

  async function refreshSingleProduct(productId, triggerBtn) {
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.querySelector('svg')?.classList.add('is-spinning');
    }

    try {
      const res = await apiFetch(`/api/products/${encodeURIComponent(productId)}/refresh`, {
        method: 'POST',
      });
      if (res?.product) {
        updateProductRowInPlace(res.product);
        showToast(`"${res.product.name || res.product.asin}" güncel Amazon & Akakçe verisi yenilendi.`, 'success');
        if (String(state.activeModalProductId) === String(productId) && $('#product-modal')?.open) {
          openProductModal(productId, { alreadyOpen: true });
        }
      } else {
        await loadProducts();
        showToast('Ürün verileri yenilendi.', 'success');
      }
    } catch (err) {
      showToast(`Ürün yenilenemedi: ${err.message}`, 'error');
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.querySelector('svg')?.classList.remove('is-spinning');
      }
    }
  }

  async function deleteProductById(productId) {
    try {
      await apiFetch(`/api/products/${encodeURIComponent(productId)}`, { method: 'DELETE' });
      state.products = state.products.filter((p) => String(p.id) !== String(productId));
      renderProductsTable();
      loadStatus();
      showToast('Ürün takip listesinden silindi.', 'success');
    } catch (err) {
      showToast(`Ürün silinemedi: ${err.message}`, 'error');
    }
  }

  function initProductTableEvents() {
    const tbody = $('#products-tbody');
    if (!tbody) return;

    // Input/buton etkileşimleri satırın grafik modalını açmasın
    tbody.addEventListener('click', (event) => {
      const target = event.target;

      // Hedef kaydet butonu
      const saveBtn = target.closest('[data-save-target]');
      if (saveBtn) {
        event.stopPropagation();
        const pid = saveBtn.dataset.saveTarget;
        const input = saveBtn.closest('.target-edit-group')?.querySelector('.target-price-input');
        if (input) saveInlineTargetPrice(pid, input, saveBtn);
        return;
      }

      // Tekil ürün yenile
      const refreshBtn = target.closest('[data-refresh-product]');
      if (refreshBtn) {
        event.stopPropagation();
        refreshSingleProduct(refreshBtn.dataset.refreshProduct, refreshBtn);
        return;
      }

      // Ürün sil
      const deleteBtn = target.closest('[data-delete-product]');
      if (deleteBtn) {
        event.stopPropagation();
        const pid = deleteBtn.dataset.deleteProduct;
        const prod = state.products.find((p) => String(p.id) === String(pid));
        openConfirmDialog(
          'Ürünü Sil',
          `"${prod?.name || prod?.asin || 'Bu ürün'}" takip listesinden ve fiyat geçmişinden kalıcı olarak silinsin mi?`,
          'Evet, Sil',
          () => deleteProductById(pid)
        );
        return;
      }

      // Grafik / detay açma butonu
      const openBtn = target.closest('[data-open-modal]');
      if (openBtn) {
        event.stopPropagation();
        openProductModal(openBtn.dataset.openModal);
        return;
      }

      // Link, input veya data-stop-row-click alanı tıklandıysa modalı açma
      if (target.closest('a, button, input, select, textarea, label, [data-stop-row-click]')) {
        event.stopPropagation();
        return;
      }

      // Satıra tıklama -> Ürün Detay & Grafik Modalı aç
      const row = target.closest('tr.product-row');
      if (row?.dataset.productId) {
        openProductModal(row.dataset.productId);
      }
    });

    tbody.addEventListener('input', (event) => {
      const input = event.target.closest('.target-price-input');
      if (!input) return;
      const btn = input.closest('.target-edit-group')?.querySelector('.target-save-btn');
      if (btn) {
        btn.classList.toggle('is-dirty', input.value.trim() !== (input.dataset.savedValue ?? ''));
      }
    });

    tbody.addEventListener('keydown', (event) => {
      const input = event.target.closest('.target-price-input');
      if (!input) return;
      if (event.key === 'Enter') {
        event.preventDefault();
        event.stopPropagation();
        const btn = input.closest('.target-edit-group')?.querySelector('.target-save-btn');
        saveInlineTargetPrice(input.dataset.productId, input, btn).then(() => input.blur());
      } else if (event.key === 'Escape') {
        input.value = input.dataset.savedValue ?? '';
        const btn = input.closest('.target-edit-group')?.querySelector('.target-save-btn');
        btn?.classList.remove('is-dirty');
        input.blur();
      }
    });

    tbody.addEventListener(
      'blur',
      (event) => {
        const input = event.target.closest('.target-price-input');
        if (!input) return;
        const btn = input.closest('.target-edit-group')?.querySelector('.target-save-btn');
        if (input.value.trim() !== (input.dataset.savedValue ?? '')) {
          saveInlineTargetPrice(input.dataset.productId, input, btn);
        }
      },
      true
    );

    // Arama & Filtre chipleri
    $('#product-search')?.addEventListener('input', (e) => {
      state.productSearch = e.target.value;
      renderProductsTable();
    });

    $('#product-filter-chips')?.addEventListener('click', (e) => {
      const chip = e.target.closest('[data-filter]');
      if (!chip) return;
      state.productFilter = chip.dataset.filter;
      $$('#product-filter-chips .chip').forEach((c) => {
        const active = c === chip;
        c.classList.toggle('active', active);
        c.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
      renderProductsTable();
    });

    $('#btn-reload-products')?.addEventListener('click', async () => {
      await Promise.allSettled([loadStatus(), loadProducts(), loadRejected(), loadNotifications()]);
      showToast('Tüm veriler sunucudan güncellendi.', 'info', 2500);
    });
  }

  /* ==========================================================================
     Yüksek Çözünürlüklü Etkileşimli HTML5 Canvas Fiyat Geçmişi Grafiği
     ========================================================================== */
  const priceChart = (() => {
    let canvas = null;
    let tooltip = null;
    let container = null;
    let currentPlot = null;
    let hoverIndex = -1;

    function getThemeColors() {
      const styles = getComputedStyle(document.documentElement);
      const isDark =
        document.documentElement.dataset.theme === 'dark' ||
        (!document.documentElement.dataset.theme && darkMediaQuery.matches);
      return {
        text: styles.getPropertyValue('--text-secondary').trim() || (isDark ? '#94a3b8' : '#475569'),
        textStrong: styles.getPropertyValue('--text-primary').trim() || (isDark ? '#f1f5f9' : '#0f172a'),
        grid: isDark ? 'rgba(148, 163, 184, 0.16)' : 'rgba(15, 23, 42, 0.09)',
        surface: styles.getPropertyValue('--bg-subtle').trim() || (isDark ? '#16223a' : '#f8fafc'),
        amazon: '#f97316',
        amazonFillTop: isDark ? 'rgba(249, 115, 22, 0.28)' : 'rgba(249, 115, 22, 0.18)',
        amazonFillBottom: 'rgba(249, 115, 22, 0.0)',
        akakce: '#10b981',
        lowest: '#3b82f6',
        target: isDark ? '#818cf8' : '#4f46e5',
        crosshair: isDark ? 'rgba(241, 245, 249, 0.3)' : 'rgba(15, 23, 42, 0.22)',
      };
    }

    function hideTooltip() {
      hoverIndex = -1;
      if (tooltip) tooltip.hidden = true;
    }

    function prepareCanvas() {
      canvas = $('#price-history-canvas');
      tooltip = $('#chart-tooltip');
      container = $('#chart-container');
      if (!canvas || !container) return null;

      const rect = container.getBoundingClientRect();
      const width = Math.max(260, Math.floor(rect.width - 16));
      const height = Math.max(200, Math.floor(rect.height - 16));
      const dpr = Math.min(window.devicePixelRatio || 1, 2.5);

      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;

      const ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return { ctx, width, height };
    }

    function formatAxisTL(v) {
      if (v >= 100000) return `${(v / 1000).toFixed(0)}K`;
      if (v >= 10000) return `${(v / 1000).toFixed(1).replace(/\.0$/, '')}K`;
      return tlCompactFormatter.format(Math.round(v));
    }

    function drawSingleSnapshotMode(ctx, width, height, data, colors) {
      const { product, points } = data;
      const latest = points[0] || {};
      const amazonPrice = toPositivePrice(latest.amazon_price ?? product.current_amazon_price);
      const akakcePrice = toPositivePrice(
        latest.akakce_competitor_min_price ??
          latest.competitor_min_price ??
          latest.akakce_min_price ??
          getMarketReference(product).price
      );
      const lowestPrice = toPositivePrice(product.lowest_seen_price);
      const targetPrice = toPositivePrice(product.target_price);
      const recordedAt = latest.recorded_at || product.last_checked_at || product.created_at;

      const bars = [];
      if (amazonPrice !== null) {
        bars.push({
          label: 'Amazon Fiyatı',
          value: amazonPrice,
          color: colors.amazon,
          meta: product.current_seller || 'Amazon.com.tr',
        });
      }
      if (akakcePrice !== null) {
        bars.push({
          label: 'Türkiye En Ucuz',
          value: akakcePrice,
          color: colors.akakce,
          meta: getMarketReference(product).store || 'Akakçe',
        });
      }
      if (lowestPrice !== null && lowestPrice !== amazonPrice) {
        bars.push({
          label: 'Görülen En Dip',
          value: lowestPrice,
          color: colors.lowest,
          meta: product.lowest_seen_at ? formatShortDate(product.lowest_seen_at) : 'Tarihçe',
        });
      }

      if (bars.length === 0 && targetPrice === null) {
        ctx.fillStyle = colors.text;
        ctx.font = '600 13px system-ui, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('Bu ürün için henüz fiyat ölçümü kaydedilmedi.', width / 2, height / 2);
        currentPlot = null;
        return;
      }

      const values = bars.map((b) => b.value);
      if (targetPrice !== null) values.push(targetPrice);
      const maxVal = Math.max(...values) * 1.15;
      const minVal = 0;

      const pad = { top: 28, right: 24, bottom: 44, left: 68 };
      const plotW = width - pad.left - pad.right;
      const plotH = height - pad.top - pad.bottom;

      const yScale = (val) => pad.top + plotH - ((val - minVal) / (maxVal - minVal || 1)) * plotH;

      // Y ızgaraları
      const ticks = 4;
      ctx.font = '600 11px system-ui, sans-serif';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      for (let i = 0; i <= ticks; i++) {
        const val = minVal + ((maxVal - minVal) * i) / ticks;
        const y = yScale(val);
        ctx.strokeStyle = colors.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(pad.left, y);
        ctx.lineTo(width - pad.right, y);
        ctx.stroke();

        ctx.fillStyle = colors.text;
        ctx.fillText(`${formatAxisTL(val)} TL`, pad.left - 8, y);
      }

      // Barlar + üst nokta
      const hitItems = [];
      const count = Math.max(bars.length, 1);
      const slotW = plotW / count;
      const barW = Math.min(72, Math.max(28, slotW * 0.44));

      bars.forEach((bar, i) => {
        const cx = pad.left + slotW * i + slotW / 2;
        const x = cx - barW / 2;
        const y = yScale(bar.value);
        const h = Math.max(4, pad.top + plotH - y);
        const isHovered = hoverIndex === i;

        ctx.save();
        ctx.fillStyle = bar.color;
        ctx.globalAlpha = isHovered ? 0.95 : 0.82;
        if (typeof ctx.roundRect === 'function') {
          ctx.beginPath();
          ctx.roundRect(x, y, barW, h, [8, 8, 2, 2]);
          ctx.fill();
        } else {
          ctx.fillRect(x, y, barW, h);
        }
        ctx.restore();

        // Değer etiketi
        ctx.fillStyle = colors.textStrong;
        ctx.font = '700 11.5px system-ui, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'bottom';
        ctx.fillText(formatTLCompact(bar.value), cx, y - 6);

        // X ekseni etiketi
        ctx.fillStyle = colors.text;
        ctx.font = '600 11px system-ui, sans-serif';
        ctx.textBaseline = 'top';
        ctx.fillText(bar.label, cx, pad.top + plotH + 10);

        hitItems.push({
          x: cx,
          y,
          rect: { left: x - 8, right: x + barW + 8, top: pad.top, bottom: pad.top + plotH },
          tooltip: {
            date: recordedAt ? formatDateTime(recordedAt) : 'Anlık Ölçüm',
            rows: [
              { label: bar.label, value: formatTL(bar.value), color: bar.color },
              { label: 'Kaynak', value: bar.meta, color: null },
              ...(targetPrice !== null ? [{ label: 'Hedef Fiyatım', value: formatTL(targetPrice), color: colors.target }] : []),
            ],
          },
        });
      });

      // Kesikli Hedef Fiyat Çizgisi
      if (targetPrice !== null) {
        const ty = yScale(targetPrice);
        ctx.save();
        ctx.strokeStyle = colors.target;
        ctx.lineWidth = 2;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(pad.left, ty);
        ctx.lineTo(width - pad.right, ty);
        ctx.stroke();
        ctx.setLineDash([]);

        const tagText = `Hedef: ${formatTLCompact(targetPrice)}`;
        ctx.font = '700 11px system-ui, sans-serif';
        const tw = ctx.measureText(tagText).width + 12;
        const tx = width - pad.right - tw;
        const tyBox = Math.max(pad.top, ty - 22);
        ctx.fillStyle = colors.target;
        if (typeof ctx.roundRect === 'function') {
          ctx.beginPath();
          ctx.roundRect(tx, tyBox, tw, 18, 5);
          ctx.fill();
        } else {
          ctx.fillRect(tx, tyBox, tw, 18);
        }
        ctx.fillStyle = '#ffffff';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(tagText, tx + tw / 2, tyBox + 9);
        ctx.restore();
      }

      currentPlot = { mode: 'bars', hitItems, width, height };
    }

    function drawTimeSeriesMode(ctx, width, height, data, colors) {
      const { product, points } = data;
      const targetPrice = toPositivePrice(product.target_price);

      const allPrices = [];
      for (const pt of points) {
        if (pt.amazon !== null) allPrices.push(pt.amazon);
        if (pt.akakce !== null) allPrices.push(pt.akakce);
      }
      if (targetPrice !== null) allPrices.push(targetPrice);

      if (allPrices.length === 0) {
        drawSingleSnapshotMode(ctx, width, height, data, colors);
        return;
      }

      let minVal = Math.min(...allPrices);
      let maxVal = Math.max(...allPrices);
      const span = maxVal - minVal;
      const margin = span > 0 ? span * 0.14 : Math.max(maxVal * 0.1, 100);
      minVal = Math.max(0, minVal - margin);
      maxVal = maxVal + margin;

      const pad = { top: 24, right: 24, bottom: 38, left: 68 };
      const plotW = width - pad.left - pad.right;
      const plotH = height - pad.top - pad.bottom;

      const xScale = (i) => pad.left + (points.length === 1 ? plotW / 2 : (i / (points.length - 1)) * plotW);
      const yScale = (val) => pad.top + plotH - ((val - minVal) / (maxVal - minVal || 1)) * plotH;

      // Y ızgaraları
      const ticks = 4;
      ctx.font = '600 11px system-ui, sans-serif';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      for (let i = 0; i <= ticks; i++) {
        const val = minVal + ((maxVal - minVal) * i) / ticks;
        const y = yScale(val);
        ctx.strokeStyle = colors.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(pad.left, y);
        ctx.lineTo(width - pad.right, y);
        ctx.stroke();

        ctx.fillStyle = colors.text;
        ctx.fillText(`${formatAxisTL(val)} TL`, pad.left - 8, y);
      }

      // X ekseni tarih etiketleri (en fazla 6 etiket)
      const labelStep = Math.max(1, Math.ceil(points.length / 6));
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      ctx.fillStyle = colors.text;
      points.forEach((pt, i) => {
        if (i === 0 || i === points.length - 1 || i % labelStep === 0) {
          ctx.fillText(formatShortDate(pt.date), xScale(i), pad.top + plotH + 10);
        }
      });

      // Kesikli Hedef Fiyat Çizgisi
      if (targetPrice !== null) {
        const ty = yScale(targetPrice);
        ctx.save();
        ctx.strokeStyle = colors.target;
        ctx.lineWidth = 1.8;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(pad.left, ty);
        ctx.lineTo(width - pad.right, ty);
        ctx.stroke();
        ctx.setLineDash([]);

        const tagText = `Hedef: ${formatTLCompact(targetPrice)}`;
        ctx.font = '700 10.5px system-ui, sans-serif';
        const tw = ctx.measureText(tagText).width + 12;
        const tx = width - pad.right - tw;
        const tyBox = Math.max(pad.top, Math.min(pad.top + plotH - 18, ty - 20));
        ctx.fillStyle = colors.target;
        if (typeof ctx.roundRect === 'function') {
          ctx.beginPath();
          ctx.roundRect(tx, tyBox, tw, 18, 5);
          ctx.fill();
        } else {
          ctx.fillRect(tx, tyBox, tw, 18);
        }
        ctx.fillStyle = '#ffffff';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(tagText, tx + tw / 2, tyBox + 9);
        ctx.restore();
      }

      // Amazon alan dolgusu
      const amazonPts = points.map((pt, i) => (pt.amazon !== null ? { x: xScale(i), y: yScale(pt.amazon) } : null)).filter(Boolean);
      if (amazonPts.length >= 2) {
        const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
        grad.addColorStop(0, colors.amazonFillTop);
        grad.addColorStop(1, colors.amazonFillBottom);
        ctx.beginPath();
        ctx.moveTo(amazonPts[0].x, pad.top + plotH);
        for (const p of amazonPts) ctx.lineTo(p.x, p.y);
        ctx.lineTo(amazonPts[amazonPts.length - 1].x, pad.top + plotH);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();
      }

      // Akakçe çizgisi (yeşil)
      ctx.save();
      ctx.strokeStyle = colors.akakce;
      ctx.lineWidth = 2.4;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.beginPath();
      let started = false;
      points.forEach((pt, i) => {
        if (pt.akakce === null) {
          started = false;
          return;
        }
        const x = xScale(i);
        const y = yScale(pt.akakce);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
      ctx.restore();

      // Amazon çizgisi (turuncu)
      ctx.save();
      ctx.strokeStyle = colors.amazon;
      ctx.lineWidth = 2.7;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.beginPath();
      started = false;
      points.forEach((pt, i) => {
        if (pt.amazon === null) {
          started = false;
          return;
        }
        const x = xScale(i);
        const y = yScale(pt.amazon);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
      ctx.restore();

      // Hover dikey kılavuz çizgisi
      if (hoverIndex >= 0 && hoverIndex < points.length) {
        const hx = xScale(hoverIndex);
        ctx.save();
        ctx.strokeStyle = colors.crosshair;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.moveTo(hx, pad.top);
        ctx.lineTo(hx, pad.top + plotH);
        ctx.stroke();
        ctx.restore();
      }

      // Veri noktaları
      const showAllDots = points.length <= 35;
      points.forEach((pt, i) => {
        const isHover = i === hoverIndex;
        if (!showAllDots && !isHover) return;
        const x = xScale(i);
        if (pt.akakce !== null) {
          const y = yScale(pt.akakce);
          ctx.beginPath();
          ctx.arc(x, y, isHover ? 5.5 : 3.2, 0, Math.PI * 2);
          ctx.fillStyle = colors.akakce;
          ctx.fill();
          if (isHover) {
            ctx.strokeStyle = '#ffffff';
            ctx.lineWidth = 2;
            ctx.stroke();
          }
        }
        if (pt.amazon !== null) {
          const y = yScale(pt.amazon);
          ctx.beginPath();
          ctx.arc(x, y, isHover ? 6 : 3.5, 0, Math.PI * 2);
          ctx.fillStyle = colors.amazon;
          ctx.fill();
          if (isHover) {
            ctx.strokeStyle = '#ffffff';
            ctx.lineWidth = 2;
            ctx.stroke();
          }
        }
      });

      const hitItems = points.map((pt, i) => {
        const rows = [];
        if (pt.amazon !== null) rows.push({ label: 'Amazon', value: formatTL(pt.amazon), color: colors.amazon });
        if (pt.akakce !== null) rows.push({ label: 'Türkiye En Ucuz', value: formatTL(pt.akakce), color: colors.akakce });
        if (targetPrice !== null) rows.push({ label: 'Hedef Fiyatım', value: formatTL(targetPrice), color: colors.target });
        if (pt.deal_score !== null) rows.push({ label: 'Fırsat Puanı', value: `${Math.round(pt.deal_score)}/100`, color: null });
        if (pt.seller) rows.push({ label: 'Satıcı', value: pt.seller, color: null });
        return {
          x: xScale(i),
          y: pt.amazon !== null ? yScale(pt.amazon) : (pt.akakce !== null ? yScale(pt.akakce) : pad.top + plotH / 2),
          tooltip: {
            date: formatDateTime(pt.date),
            rows,
          },
        };
      });

      currentPlot = { mode: 'line', hitItems, width, height, pad };
    }

    function render(data) {
      if (!data) return;
      const setup = prepareCanvas();
      if (!setup) return;
      const { ctx, width, height } = setup;
      const colors = getThemeColors();

      ctx.clearRect(0, 0, width, height);

      if (data.points.length >= 2) {
        drawTimeSeriesMode(ctx, width, height, data, colors);
      } else {
        drawSingleSnapshotMode(ctx, width, height, data, colors);
      }

      if (canvas) {
        const count = data.points.length;
        canvas.setAttribute(
          'aria-label',
          `${data.product?.name || 'Ürün'} fiyat geçmişi grafiği, ${count} kayıt.`
        );
      }
    }

    function showTooltipFor(item) {
      if (!tooltip || !container || !item) return;
      tooltip.innerHTML = `
        <div class="chart-tooltip-date">${escapeHtml(item.tooltip.date)}</div>
        ${item.tooltip.rows
          .map(
            (r) => `
          <div class="chart-tooltip-row">
            <span>${r.color ? `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${r.color};margin-inline-end:6px;"></span>` : ''}${escapeHtml(r.label)}</span>
            <strong>${escapeHtml(r.value)}</strong>
          </div>
        `
          )
          .join('')}
      `;
      tooltip.hidden = false;

      const cRect = container.getBoundingClientRect();
      const tRect = tooltip.getBoundingClientRect();
      let left = item.x + 18;
      if (left + tRect.width > cRect.width - 10) {
        left = Math.max(10, item.x - tRect.width - 14);
      }
      let top = Math.max(10, Math.min(cRect.height - tRect.height - 10, item.y - tRect.height / 2));
      tooltip.style.left = `${Math.round(left)}px`;
      tooltip.style.top = `${Math.round(top)}px`;
    }

    function handlePointerMove(event) {
      if (!currentPlot || !canvas || !state.activeModalChartData) return;
      const rect = canvas.getBoundingClientRect();
      const mx = event.clientX - rect.left;
      const my = event.clientY - rect.top;

      let bestIdx = -1;
      if (currentPlot.mode === 'bars') {
        bestIdx = currentPlot.hitItems.findIndex(
          (item) => mx >= item.rect.left && mx <= item.rect.right && my >= item.rect.top && my <= item.rect.bottom
        );
      } else {
        let bestDist = Infinity;
        currentPlot.hitItems.forEach((item, i) => {
          const d = Math.abs(item.x - mx);
          if (d < bestDist) {
            bestDist = d;
            bestIdx = i;
          }
        });
        if (bestDist > 60) bestIdx = -1;
      }

      if (bestIdx !== hoverIndex) {
        hoverIndex = bestIdx;
        render(state.activeModalChartData);
      }

      if (bestIdx >= 0) {
        showTooltipFor(currentPlot.hitItems[bestIdx]);
      } else if (tooltip) {
        tooltip.hidden = true;
      }
    }

    function init() {
      const c = $('#price-history-canvas');
      const wrap = $('#chart-container');
      if (!c || !wrap) return;

      c.addEventListener('pointermove', handlePointerMove);
      c.addEventListener('pointerleave', () => {
        if (hoverIndex !== -1) {
          hoverIndex = -1;
          if (state.activeModalChartData) render(state.activeModalChartData);
        }
        if (tooltip) tooltip.hidden = true;
      });

      if (typeof ResizeObserver !== 'undefined') {
        const ro = new ResizeObserver(() => {
          if (state.activeModalChartData && $('#product-modal')?.open) {
            render(state.activeModalChartData);
          }
        });
        ro.observe(wrap);
      }
    }

    return { init, render, hideTooltip };
  })();

  /* ==========================================================================
     Modal 1: Ürün Detay, Fiyat Geçmişi Grafiği & Akakçe Kıyaslama
     ========================================================================== */
  function renderProductModalContent(product, historyRows = [], notifRows = []) {
    const title = product.name || product.asin || 'Ürün Detayı';
    const imgUrl = safeUrl(product.image_url);
    const amazonUrl = safeUrl(product.url) || (product.asin ? `https://www.amazon.com.tr/dp/${encodeURIComponent(product.asin)}` : '#');
    const akakceUrl = safeUrl(product.akakce_url);
    const market = getMarketReference(product);
    const amazonPrice = toPositivePrice(product.current_amazon_price);
    const lowestPrice = toPositivePrice(product.lowest_seen_price);
    const targetPrice = toPositivePrice(product.target_price);
    const score = toNumber(product.deal_score);
    const verdict = classifyVerdict(score, product.deal_verdict, amazonPrice !== null);
    const sellerInfo = classifySeller(product.current_seller, product.condition_label);

    $('#product-modal-title').textContent = title;

    const imgEl = $('#modal-product-img');
    const fallbackEl = $('#modal-product-thumb-fallback');
    if (imgUrl) {
      imgEl.src = imgUrl;
      imgEl.hidden = false;
      fallbackEl.hidden = true;
      imgEl.onerror = () => {
        imgEl.hidden = true;
        fallbackEl.hidden = false;
      };
    } else {
      imgEl.hidden = true;
      fallbackEl.hidden = false;
    }

    $('#modal-product-meta').innerHTML = `
      ${product.asin ? `<span class="asin-code">${escapeHtml(product.asin)}</span>` : ''}
      <span class="seller-badge ${sellerInfo.cls}">${sellerInfo.icon} ${escapeHtml(sellerInfo.label)}</span>
      ${product.category_tag ? `<span class="tag-badge tag-neutral">${escapeHtml(product.category_tag)}</span>` : ''}
      ${product.last_checked_at ? `<span class="muted-text">Son kontrol: ${escapeHtml(formatDateTime(product.last_checked_at))}</span>` : ''}
    `;

    $('#modal-amazon-link').href = amazonUrl;
    const akakceLinkEl = $('#modal-akakce-link');
    if (akakceUrl) {
      akakceLinkEl.href = akakceUrl;
      akakceLinkEl.hidden = false;
    } else {
      akakceLinkEl.hidden = true;
    }

    // Modal KPI Şeridi
    $('#modal-kpi-strip').innerHTML = `
      <div class="modal-kpi-box">
        <span class="kpi-label">Güncel Amazon</span>
        <span class="modal-kpi-val">${escapeHtml(formatTL(amazonPrice))}</span>
        <span class="muted-text">${product.in_stock === false || product.in_stock === 0 ? 'Stokta yok' : 'Stokta'}</span>
      </div>
      <div class="modal-kpi-box">
        <span class="kpi-label">Türkiye En Ucuz (Akakçe)</span>
        <span class="modal-kpi-val">${escapeHtml(formatTL(market.price))}</span>
        <span class="muted-text">${escapeHtml(market.store || 'Veri bekleniyor')}</span>
      </div>
      <div class="modal-kpi-box">
        <span class="kpi-label">Görülen En Dip Fiyat</span>
        <span class="modal-kpi-val">${escapeHtml(formatTL(lowestPrice))}</span>
        <span class="muted-text">${product.lowest_seen_at ? escapeHtml(formatShortDate(product.lowest_seen_at)) : 'İlk kayıt'}</span>
      </div>
      <div class="modal-kpi-box">
        <span class="kpi-label">Benim Hedef Fiyatım</span>
        <span class="modal-kpi-val">${escapeHtml(formatTL(targetPrice))}</span>
        <span class="muted-text">${amazonPrice !== null && targetPrice !== null && amazonPrice <= targetPrice ? '🎯 Hedef tuttu!' : 'Anlık tablodan düzenlenebilir'}</span>
      </div>
      <div class="modal-kpi-box">
        <span class="kpi-label">Akıllı Fırsat Puanı</span>
        <span class="modal-kpi-val">${score !== null ? `${Math.round(score)}/100` : '—'}</span>
        <span class="verdict-pill ${verdict.badgeClass}">${verdict.label}</span>
      </div>
    `;

    // Akıllı Hakem Kararı Bandı
    const banner = $('#modal-verdict-banner');
    banner.className = `verdict-banner ${verdict.bannerClass}`;
    banner.innerHTML = `
      <div>
        <strong>Akıllı Piyasa Hakemi Kararı:</strong>
        <span>${escapeHtml(product.deal_reason || 'Amazon fiyatı, Akakçe Türkiye piyasa ortalaması ve en ucuz rakip verilerine göre değerlendirildi.')}</span>
      </div>
      <span class="verdict-pill ${verdict.badgeClass}">${verdict.label} (${score !== null ? `${Math.round(score)}/100` : '—'})</span>
    `;

    // Grafik noktalarını hazırla (tarih sırasıyla)
    const normalizedPoints = (Array.isArray(historyRows) ? historyRows : [])
      .map((row) => ({
        date: row.recorded_at || row.created_at,
        amazon: toPositivePrice(row.amazon_price),
        akakce: toPositivePrice(row.akakce_competitor_min_price ?? row.competitor_min_price ?? row.akakce_min_price),
        seller: row.seller || '',
        deal_score: toNumber(row.deal_score),
        recorded_at: row.recorded_at,
        amazon_price: row.amazon_price,
        akakce_min_price: row.akakce_min_price,
        akakce_competitor_min_price: row.akakce_competitor_min_price,
        competitor_min_price: row.competitor_min_price,
      }))
      .filter((pt) => pt.amazon !== null || pt.akakce !== null)
      .sort((a, b) => (parseDate(a.date)?.getTime() || 0) - (parseDate(b.date)?.getTime() || 0));

    $('#chart-subtitle').textContent =
      normalizedPoints.length >= 2
        ? `${normalizedPoints.length} fiyat ölçümü üzerinden zaman serisi grafiği (fareyle gezinerek detayları görün).`
        : 'İlk ölçüm kıyaslama görünümü — yeni taramalar eklendikçe zaman çizgisi grafiği otomatik oluşur.';

    state.activeModalChartData = { product, points: normalizedPoints };
    window.requestAnimationFrame(() => priceChart.render(state.activeModalChartData));

    // Akakçe Türkiye Mağaza Fiyat Kıyaslaması
    const offers = parseOffers(product.akakce_offers);
    const offersEl = $('#modal-offers-list');
    const offersSubtitle = $('#offers-subtitle');

    if (offers.length > 0) {
      offersSubtitle.textContent = `${offers.length} Türkiye mağazası fiyata göre sıralandı${product.akakce_market_median ? ` • Piyasa Medyanı: ${formatTL(product.akakce_market_median)}` : ''}.`;
      offersEl.innerHTML = offers
        .map((offer, i) => {
          const isCheapest = i === 0;
          let diffLabel = '';
          if (amazonPrice !== null) {
            const diff = offer.price - amazonPrice;
            if (Math.abs(diff) <= 1) diffLabel = 'Amazon ile eşit';
            else if (diff > 0) diffLabel = `Amazon'dan +${formatTLCompact(diff)} pahalı`;
            else diffLabel = `Amazon'dan ${formatTLCompact(Math.abs(diff))} ucuz`;
          }
          return `
            <div class="offer-card ${isCheapest ? 'offer-cheapest' : ''} ${offer.isAmazon ? 'offer-amazon' : ''}">
              <div class="offer-store-block">
                <span class="offer-store-name" title="${escapeHtml(offer.store)}">
                  ${isCheapest ? '🏆 ' : ''}${escapeHtml(offer.store)}
                </span>
                <span class="muted-text">${escapeHtml(offer.shipping || diffLabel || (isCheapest ? 'En ucuz mağaza' : 'Türkiye satıcısı'))}</span>
              </div>
              <div class="offer-price-block">
                <span class="offer-price">${escapeHtml(formatTL(offer.price))}</span>
                ${offer.url ? `<a class="mini-link" href="${escapeHtml(offer.url)}" target="_blank" rel="noopener noreferrer">Mağazaya Git ↗</a>` : ''}
              </div>
            </div>
          `;
        })
        .join('');
    } else if (market.price !== null) {
      offersSubtitle.textContent = 'Akakçe en ucuz piyasa özeti gösteriliyor.';
      offersEl.innerHTML = `
        <div class="offer-card offer-cheapest">
          <div class="offer-store-block">
            <span class="offer-store-name">🏆 ${escapeHtml(market.store || 'Akakçe En Ucuz')}</span>
            <span class="muted-text">${escapeHtml(product.akakce_title || 'Eşleşen Türkiye piyasa ilanı')}</span>
          </div>
          <div class="offer-price-block">
            <span class="offer-price">${escapeHtml(formatTL(market.price))}</span>
            ${akakceUrl ? `<a class="mini-link" href="${escapeHtml(akakceUrl)}" target="_blank" rel="noopener noreferrer">Akakçe'de İncele ↗</a>` : ''}
          </div>
        </div>
      `;
    } else {
      offersSubtitle.textContent = 'Bu ürün için henüz Akakçe mağaza eşleşmesi bulunamadı.';
      offersEl.innerHTML = `
        <div class="empty-state" style="grid-column: 1 / -1; padding: 1.25rem;">
          <span>Akakçe piyasa verisi henüz eşleşmedi. Üstteki "Yenile" butonuyla tekrar sorgulayabilirsiniz.</span>
        </div>
      `;
    }

    // Ürün özelinde gönderilmiş bildirimler
    const notifSection = $('#modal-notifications-section');
    const notifList = $('#modal-notifications-list');
    if (Array.isArray(notifRows) && notifRows.length > 0) {
      notifSection.hidden = false;
      notifList.innerHTML = notifRows
        .slice(0, 8)
        .map((n) => {
          const badge = classifyAlertType(n.alert_type);
          const nPrice = toNumber(n.notified_price ?? n.amazon_price);
          const msgPreview = stripHtmlToPlainText(n.message_preview || n.message_text || '');
          return `
            <div class="mini-notif-item">
              <span class="tag-badge ${badge.cls}">${badge.label}</span>
              <strong class="tabular-nums">${escapeHtml(formatTL(nPrice))}</strong>
              <span class="muted-text">${escapeHtml(msgPreview)}</span>
              <span class="muted-text tabular-nums">${escapeHtml(formatDateTime(n.sent_at))}</span>
            </div>
          `;
        })
        .join('');
    } else {
      notifSection.hidden = true;
    }
  }

  async function openProductModal(productId, { alreadyOpen = false } = {}) {
    const dialog = $('#product-modal');
    if (!dialog) return;
    state.activeModalProductId = productId;

    const cached = state.products.find((p) => String(p.id) === String(productId));
    if (cached) {
      renderProductModalContent(cached, [], []);
    }

    if (!alreadyOpen && !dialog.open) {
      dialog.showModal();
    }

    try {
      const data = await apiFetch(`/api/products/${encodeURIComponent(productId)}/history`);
      if (String(state.activeModalProductId) !== String(productId)) return;
      const product = data?.product || cached;
      if (product) {
        renderProductModalContent(product, data?.history || [], data?.notifications || []);
      }
    } catch (err) {
      showToast(`Fiyat geçmişi yüklenemedi: ${err.message}`, 'error');
    }
  }

  /* ==========================================================================
     Sekme 2: Kategori & Grup Kuralları + Kural Modalı
     ========================================================================== */
  function renderRules() {
    const grid = $('#rules-grid');
    if (!grid) return;

    $('#tab-count-rules').textContent = String(state.rules.length);

    if (state.rules.length === 0) {
      grid.innerHTML = `
        <div class="empty-state" style="grid-column: 1 / -1;">
          <span class="empty-state-icon" aria-hidden="true">⚙️</span>
          <strong>Henüz tanımlı kategori veya grup tarama kuralı yok.</strong>
          <span class="muted-text">"Yeni Kategori Kuralı Ekle" butonuna tıklayarak otomatik fırsat avını başlatın.</span>
        </div>
      `;
      return;
    }

    grid.innerHTML = state.rules
      .map((rule) => {
        const isActive = rule.is_active !== false && rule.is_active !== 0;
        const isDepo = String(rule.rule_type || '').toLowerCase() === 'depo';
        const isPhone = Boolean(rule.is_phone_rule);
        const mustWords = toWordList(rule.must_include_words);
        const excWords = toWordList(rule.exclude_words);
        const reqHints = toWordList(rule.required_category_hints);
        const forbidHints = toWordList(rule.forbidden_category_hints);

        const minP = toNumber(rule.min_price);
        const maxP = toNumber(rule.max_price);
        const priceRange =
          minP !== null || maxP !== null
            ? `${minP !== null ? formatTLCompact(minP) : '0 TL'} – ${maxP !== null && maxP > 0 ? formatTLCompact(maxP) : 'Limitsiz'}`
            : 'Tüm fiyatlar';

        return `
          <article class="rule-card ${isActive ? '' : 'rule-inactive'}" data-rule-id="${escapeHtml(rule.id)}">
            <div class="rule-card-head">
              <div class="rule-title-block">
                <h3 class="rule-name">${escapeHtml(rule.name || 'İsimsiz Kural')}</h3>
                <div class="rule-badges">
                  <span class="tag-badge ${isDepo ? 'tag-violet' : 'tag-info'}">${isDepo ? '📦 Amazon Depo' : '🔍 Arama Keşfi'}</span>
                  ${isPhone ? '<span class="tag-badge tag-brand">📱 Özel Telefon Kuralı: ≥50K → 5.000 TL | &lt;50K → 2.000 TL</span>' : ''}
                </div>
              </div>
              <label class="switch-label">
                <input type="checkbox" class="switch-input" role="switch" data-toggle-rule="${escapeHtml(rule.id)}" ${isActive ? 'checked' : ''} aria-label="${escapeHtml(rule.name)} kuralını aktif veya pasif yap">
                <span>${isActive ? 'Aktif' : 'Pasif'}</span>
              </label>
            </div>

            <div class="rule-specs">
              <div class="rule-spec-item">
                <span class="rule-spec-label">Anahtar Kelime</span>
                <span class="rule-spec-value">${escapeHtml(rule.keyword || '—')}</span>
              </div>
              <div class="rule-spec-item">
                <span class="rule-spec-label">Amazon Kategorisi</span>
                <span class="rule-spec-value">${escapeHtml(rule.amazon_category || 'Genel')}</span>
              </div>
              <div class="rule-spec-item">
                <span class="rule-spec-label">Fiyat Aralığı</span>
                <span class="rule-spec-value">${escapeHtml(priceRange)}</span>
              </div>
              <div class="rule-spec-item">
                <span class="rule-spec-label">Min. Gerçek İndirim</span>
                <span class="rule-spec-value">%${escapeHtml(rule.min_discount_pct ?? 0)} / ${escapeHtml(formatTLCompact(rule.min_discount_tl ?? 0))}</span>
              </div>
            </div>

            ${
              mustWords.length || excWords.length || reqHints.length || forbidHints.length
                ? `
              <div class="rule-words-section">
                ${
                  mustWords.length
                    ? `<div class="word-group"><span class="word-group-label">Zorunlu:</span>${mustWords
                        .map((w) => `<span class="word-chip word-chip-inc">+${escapeHtml(w)}</span>`)
                        .join('')}</div>`
                    : ''
                }
                ${
                  excWords.length
                    ? `<div class="word-group"><span class="word-group-label">Hariç:</span>${excWords
                        .map((w) => `<span class="word-chip word-chip-exc">-${escapeHtml(w)}</span>`)
                        .join('')}</div>`
                    : ''
                }
                ${
                  reqHints.length
                    ? `<div class="word-group"><span class="word-group-label">Kategori (+):</span>${reqHints
                        .map((w) => `<span class="word-chip word-chip-cat">${escapeHtml(w)}</span>`)
                        .join('')}</div>`
                    : ''
                }
                ${
                  forbidHints.length
                    ? `<div class="word-group"><span class="word-group-label">Kategori (-):</span>${forbidHints
                        .map((w) => `<span class="word-chip word-chip-exc">${escapeHtml(w)}</span>`)
                        .join('')}</div>`
                    : ''
                }
              </div>
            `
                : ''
            }

            <div class="rule-card-foot">
              <button type="button" class="btn btn-sm btn-secondary" data-edit-rule="${escapeHtml(rule.id)}">Düzenle</button>
              <button type="button" class="btn btn-sm btn-ghost" data-delete-rule="${escapeHtml(rule.id)}">Sil</button>
            </div>
          </article>
        `;
      })
      .join('');
  }

  function formatWordFieldForBackend(rawText) {
    const arr = toWordList(rawText);
    return state.rulesWordFormat === 'string' ? arr.join(', ') : arr;
  }

  function openRuleModal(rule = null) {
    const dialog = $('#rule-modal');
    const form = $('#rule-form');
    if (!dialog || !form) return;

    form.reset();
    FormValidation.resetFormState(form);

    const isEdit = Boolean(rule);
    $('#rule-modal-title').textContent = isEdit ? 'Kategori Kuralını Düzenle' : 'Yeni Kategori Kuralı Ekle';
    $('#btn-save-rule-label').textContent = isEdit ? 'Değişiklikleri Kaydet' : 'Kuralı Kaydet';

    $('#rule-id').value = isEdit ? String(rule.id) : '';
    $('#rule-name').value = isEdit ? (rule.name || '') : '';
    $('#rule-type').value = isEdit ? (rule.rule_type || 'search') : 'search';
    $('#rule-keyword').value = isEdit ? (rule.keyword || '') : '';
    $('#rule-amazon-category').value = isEdit ? (rule.amazon_category || '') : '';
    $('#rule-min-price').value = isEdit && toPositivePrice(rule.min_price) !== null ? rule.min_price : '';
    $('#rule-max-price').value = isEdit && toPositivePrice(rule.max_price) !== null ? rule.max_price : '';
    $('#rule-min-discount-pct').value = isEdit && rule.min_discount_pct !== null && rule.min_discount_pct !== undefined ? rule.min_discount_pct : 8;
    $('#rule-min-discount-tl').value = isEdit && rule.min_discount_tl !== null && rule.min_discount_tl !== undefined ? rule.min_discount_tl : 500;
    $('#rule-is-phone').checked = isEdit ? Boolean(rule.is_phone_rule) : false;
    $('#rule-is-active').checked = isEdit ? (rule.is_active !== false && rule.is_active !== 0) : true;
    $('#rule-must-include').value = isEdit ? toWordList(rule.must_include_words).join(', ') : '';
    $('#rule-exclude').value = isEdit ? toWordList(rule.exclude_words).join(', ') : '';
    $('#rule-req-hints').value = isEdit ? toWordList(rule.required_category_hints).join(', ') : '';
    $('#rule-forbid-hints').value = isEdit ? toWordList(rule.forbidden_category_hints).join(', ') : '';

    dialog.showModal();
  }

  function buildRulePayloadFromObject(rule, overrides = {}) {
    const merged = { ...rule, ...overrides };
    return {
      name: String(merged.name || '').trim(),
      rule_type: merged.rule_type || 'search',
      keyword: String(merged.keyword || '').trim(),
      amazon_category: String(merged.amazon_category || '').trim(),
      min_price: toNumber(merged.min_price) ?? 0,
      max_price: toNumber(merged.max_price) ?? 0,
      min_discount_pct: toNumber(merged.min_discount_pct) ?? 0,
      min_discount_tl: toNumber(merged.min_discount_tl) ?? 0,
      is_phone_rule: Boolean(merged.is_phone_rule),
      must_include_words:
        state.rulesWordFormat === 'string'
          ? toWordList(merged.must_include_words).join(', ')
          : toWordList(merged.must_include_words),
      exclude_words:
        state.rulesWordFormat === 'string'
          ? toWordList(merged.exclude_words).join(', ')
          : toWordList(merged.exclude_words),
      required_category_hints:
        state.rulesWordFormat === 'string'
          ? toWordList(merged.required_category_hints).join(', ')
          : toWordList(merged.required_category_hints),
      forbidden_category_hints:
        state.rulesWordFormat === 'string'
          ? toWordList(merged.forbidden_category_hints).join(', ')
          : toWordList(merged.forbidden_category_hints),
      is_active: Boolean(merged.is_active),
    };
  }

  function initRulesEvents() {
    $('#btn-add-rule')?.addEventListener('click', () => openRuleModal(null));

    $('#rules-grid')?.addEventListener('click', (event) => {
      const editBtn = event.target.closest('[data-edit-rule]');
      if (editBtn) {
        const rule = state.rules.find((r) => String(r.id) === String(editBtn.dataset.editRule));
        if (rule) openRuleModal(rule);
        return;
      }

      const deleteBtn = event.target.closest('[data-delete-rule]');
      if (deleteBtn) {
        const rule = state.rules.find((r) => String(r.id) === String(deleteBtn.dataset.deleteRule));
        if (!rule) return;
        openConfirmDialog(
          'Kuralı Sil',
          `"${rule.name}" kuralı silinsin mi? Bu kural artık otomatik taramalarda kullanılmayacaktır.`,
          'Kuralı Sil',
          async () => {
            try {
              await apiFetch(`/api/rules/${encodeURIComponent(rule.id)}`, { method: 'DELETE' });
              state.rules = state.rules.filter((r) => String(r.id) !== String(rule.id));
              renderRules();
              loadStatus();
              showToast(`"${rule.name}" kuralı silindi.`, 'success');
            } catch (err) {
              showToast(`Kural silinemedi: ${err.message}`, 'error');
            }
          }
        );
      }
    });

    $('#rules-grid')?.addEventListener('change', async (event) => {
      const toggle = event.target.closest('[data-toggle-rule]');
      if (!toggle) return;
      const ruleId = toggle.dataset.toggleRule;
      const rule = state.rules.find((r) => String(r.id) === String(ruleId));
      if (!rule) return;

      const nextActive = toggle.checked;
      toggle.disabled = true;
      try {
        const payload = buildRulePayloadFromObject(rule, { is_active: nextActive });
        await apiFetch(`/api/rules/${encodeURIComponent(ruleId)}`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        rule.is_active = nextActive;
        renderRules();
        loadStatus();
        showToast(`"${rule.name}" kuralı ${nextActive ? 'aktifleştirildi' : 'pasifleştirildi'}.`, 'success');
      } catch (err) {
        toggle.checked = !nextActive;
        showToast(`Kural durumu değiştirilemedi: ${err.message}`, 'error');
      } finally {
        toggle.disabled = false;
      }
    });

    $('#rule-form')?.addEventListener('submit', async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      if (!FormValidation.validateForm(form)) return;

      const saveBtn = $('#btn-save-rule');
      const spinner = saveBtn.querySelector('.spinner-inline');
      saveBtn.disabled = true;
      if (spinner) spinner.hidden = false;

      const ruleId = $('#rule-id').value.trim();
      const payload = {
        name: $('#rule-name').value.trim(),
        rule_type: $('#rule-type').value,
        keyword: $('#rule-keyword').value.trim(),
        amazon_category: $('#rule-amazon-category').value.trim(),
        min_price: toNumber($('#rule-min-price').value) ?? 0,
        max_price: toNumber($('#rule-max-price').value) ?? 0,
        min_discount_pct: toNumber($('#rule-min-discount-pct').value) ?? 0,
        min_discount_tl: toNumber($('#rule-min-discount-tl').value) ?? 0,
        is_phone_rule: $('#rule-is-phone').checked,
        is_active: $('#rule-is-active').checked,
        must_include_words: formatWordFieldForBackend($('#rule-must-include').value),
        exclude_words: formatWordFieldForBackend($('#rule-exclude').value),
        required_category_hints: formatWordFieldForBackend($('#rule-req-hints').value),
        forbidden_category_hints: formatWordFieldForBackend($('#rule-forbid-hints').value),
      };

      try {
        if (ruleId) {
          await apiFetch(`/api/rules/${encodeURIComponent(ruleId)}`, {
            method: 'PUT',
            body: JSON.stringify(payload),
          });
          showToast(`"${payload.name}" kuralı güncellendi.`, 'success');
        } else {
          await apiFetch('/api/rules', {
            method: 'POST',
            body: JSON.stringify(payload),
          });
          showToast(`"${payload.name}" kuralı eklendi.`, 'success');
        }
        $('#rule-modal').close();
        await Promise.allSettled([loadRules(), loadStatus()]);
      } catch (err) {
        showToast(`Kural kaydedilemedi: ${err.message}`, 'error');
      } finally {
        saveBtn.disabled = false;
        if (spinner) spinner.hidden = true;
      }
    });
  }

  /* ==========================================================================
     Sekme 3: Elenen Sahte İndirimler
     ========================================================================== */
  function renderRejected() {
    const tbody = $('#rejected-tbody');
    if (!tbody) return;

    const counts = {
      all: state.rejected.length,
      overpriced: 0,
      minor_drop: 0,
      wrong_category: 0,
      phone_threshold: 0,
      cooldown: 0,
    };

    const enriched = state.rejected.map((item) => {
      const info = classifyRejectedBucket(item);
      if (counts[info.bucket] !== undefined) counts[info.bucket] += 1;
      return { item, info };
    });

    $('#tab-count-rejected').textContent = String(state.rejected.length);
    for (const [key, val] of Object.entries(counts)) {
      const badge = $(`[data-count-for="${key}"]`);
      if (badge) badge.textContent = String(val);
    }

    const q = state.rejectedSearch.trim().toLocaleLowerCase('tr-TR');
    const visible = enriched.filter(({ item, info }) => {
      if (state.rejectedFilter !== 'all' && info.bucket !== state.rejectedFilter) return false;
      if (q) {
        const hay = `${item.product_name || item.title || ''} ${item.asin || ''} ${item.rule_name || ''} ${item.market_store || ''} ${item.reason_detail || ''} ${item.reason_code || ''}`.toLocaleLowerCase('tr-TR');
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (visible.length === 0) {
      tbody.innerHTML = `
        <tr class="empty-row">
          <td colspan="6">
            <div class="empty-state">
              <span class="empty-state-icon" aria-hidden="true">🛡️</span>
              <strong>${state.rejected.length === 0 ? 'Henüz elenen sahte indirim kaydı yok.' : 'Seçili filtreye uyan eleme kaydı bulunamadı.'}</strong>
              <span class="muted-text">Bot tarama yaptıkça piyasadan pahalı veya sahte indirimli ilanlar burada listelenir.</span>
            </div>
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = visible
      .map(({ item, info }) => {
        const amzP = toPositivePrice(item.amazon_price);
        const akaP = toPositivePrice(item.market_ref_price ?? item.akakce_price);
        const itemTitle = item.product_name || item.title || item.asin || 'İsimsiz Ürün';
        let diffTag = '';
        if (amzP !== null && akaP !== null && akaP > 0) {
          const diff = amzP - akaP;
          const pct = Math.round((Math.abs(diff) / akaP) * 100);
          if (diff > 1) {
            diffTag = `<span class="diff-badge diff-expensive">+%${pct} (+${escapeHtml(formatTLCompact(diff))})</span>`;
          } else if (diff < -1) {
            diffTag = `<span class="diff-badge diff-cheaper">-%${pct} (-${escapeHtml(formatTLCompact(Math.abs(diff)))})</span>`;
          }
        }
        const amzLink =
          safeUrl(item.url) ||
          (item.asin ? `https://www.amazon.com.tr/dp/${encodeURIComponent(item.asin)}` : '');

        return `
          <tr>
            <td class="tabular-nums" style="white-space: nowrap;">${escapeHtml(formatShortDateTime(item.rejected_at))}</td>
            <td>
              <div class="price-stack" style="white-space: normal; max-inline-size: 320px;">
                <strong style="font-size: 0.85rem;">${escapeHtml(itemTitle)}</strong>
                <div class="product-meta-line">
                  ${item.asin ? `<span class="asin-code">${escapeHtml(item.asin)}</span>` : ''}
                  ${amzLink ? `<a class="mini-link" href="${escapeHtml(amzLink)}" target="_blank" rel="noopener noreferrer">Amazon ↗</a>` : ''}
                </div>
              </div>
            </td>
            <td><span class="tag-badge tag-neutral">${escapeHtml(item.rule_name || 'Genel')}</span></td>
            <td class="tabular-nums"><strong>${escapeHtml(formatTL(amzP))}</strong></td>
            <td class="tabular-nums">
              <div class="price-stack">
                <span>${escapeHtml(formatTL(akaP))}</span>
                ${item.market_store ? `<span class="muted-text">${escapeHtml(item.market_store)}</span>` : ''}
                ${diffTag}
              </div>
            </td>
            <td>
              <div class="price-stack" style="white-space: normal; max-inline-size: 340px;">
                <span class="tag-badge ${info.cls}">${escapeHtml(info.label)}</span>
                ${item.reason_detail ? `<span class="muted-text">${escapeHtml(item.reason_detail)}</span>` : ''}
              </div>
            </td>
          </tr>
        `;
      })
      .join('');
  }

  function initRejectedEvents() {
    $('#rejected-filter-chips')?.addEventListener('click', (event) => {
      const chip = event.target.closest('[data-reason]');
      if (!chip) return;
      state.rejectedFilter = chip.dataset.reason;
      $$('#rejected-filter-chips .chip').forEach((c) => {
        const active = c === chip;
        c.classList.toggle('active', active);
        c.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
      renderRejected();
    });

    $('#rejected-search')?.addEventListener('input', (event) => {
      state.rejectedSearch = event.target.value;
      renderRejected();
    });
  }

  /* ==========================================================================
     Sekme 4: Gönderilen Alarmlar & Telegram Kontrol
     ========================================================================== */
  function renderNotifications() {
    const tbody = $('#notifications-tbody');
    if (!tbody) return;

    $('#tab-count-notifications').textContent = String(state.notifications.length);

    if (state.notifications.length === 0) {
      tbody.innerHTML = `
        <tr class="empty-row">
          <td colspan="7">
            <div class="empty-state">
              <span class="empty-state-icon" aria-hidden="true">🔔</span>
              <strong>Henüz gönderilmiş Telegram alarmı bulunmuyor.</strong>
              <span class="muted-text">Gerçek fırsat veya hedef fiyat eşleşmesi tespit edildiğinde alarmlar burada kaydedilir.</span>
            </div>
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = state.notifications
      .map((n) => {
        const badge = classifyAlertType(n.alert_type);
        const prod = state.products.find(
          (p) => (n.product_id && String(p.id) === String(n.product_id)) || (n.asin && p.asin === n.asin)
        );
        const prodName = n.product_name || prod?.name || n.asin || 'Ürün';
        const notifiedPrice = toPositivePrice(n.notified_price ?? n.amazon_price);
        const marketPrice = toPositivePrice(n.market_price ?? n.market_ref_price);
        const msgPreview = stripHtmlToPlainText(n.message_preview || n.message_text || '') || '—';
        const score = toNumber(n.deal_score);
        const verdict = classifyVerdict(score, '', true);

        return `
          <tr>
            <td class="tabular-nums" style="white-space: nowrap;">${escapeHtml(formatShortDateTime(n.sent_at))}</td>
            <td>
              <div class="price-stack">
                <span class="tag-badge ${badge.cls}">${badge.label}</span>
                ${n.sent_to_telegram === false ? '<span class="muted-text">Telegram beklemede</span>' : ''}
              </div>
            </td>
            <td>
              <div class="price-stack" style="white-space: normal; max-inline-size: 240px;">
                <strong>${escapeHtml(prodName)}</strong>
                ${n.asin ? `<span class="asin-code">${escapeHtml(n.asin)}</span>` : ''}
              </div>
            </td>
            <td class="tabular-nums"><strong>${escapeHtml(formatTL(notifiedPrice))}</strong></td>
            <td class="tabular-nums">
              <div class="price-stack">
                <span>${escapeHtml(formatTL(marketPrice))}</span>
                ${n.market_store ? `<span class="muted-text">${escapeHtml(n.market_store)}</span>` : ''}
              </div>
            </td>
            <td>
              ${
                score !== null
                  ? `<span class="verdict-pill ${verdict.badgeClass}">${Math.round(score)}/100</span>`
                  : '—'
              }
            </td>
            <td class="msg-preview-cell">${escapeHtml(msgPreview)}</td>
          </tr>
        `;
      })
      .join('');
  }

  function initTelegramCopyButtons() {
    $$('[data-copy]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const text = btn.dataset.copy;
        try {
          await navigator.clipboard.writeText(text);
          showToast(`"${text.trim()}" panoya kopyalandı.`, 'success', 2400);
        } catch {
          showToast(`Komut: ${text.trim()}`, 'info', 3000);
        }
      });
    });
  }

  /* ==========================================================================
     Üst Çubuk Aksiyonları & Tek Linkle Hızlı Ürün Ekleme
     ========================================================================== */
  function initHeaderAndQuickAdd() {
    // Şimdi Tara
    $('#btn-scan-now')?.addEventListener('click', async () => {
      const btn = $('#btn-scan-now');
      btn.disabled = true;
      btn.querySelector('.scan-icon')?.classList.add('is-spinning');
      $('#btn-scan-label').textContent = 'Başlatılıyor...';

      try {
        const res = await apiFetch('/api/scan-now', { method: 'POST' });
        showToast(res?.message || 'Tam tarama başlatıldı. Sonuçlar otomatik güncellenecek.', 'info');
        state.wasScanning = true;
        await loadStatus();
        schedulePolling(true);
      } catch (err) {
        showToast(`Tarama başlatılamadı: ${err.message}`, 'error');
        await loadStatus();
      }
    });

    // Sustur / Devam Et
    $('#btn-toggle-mute')?.addEventListener('click', async () => {
      const currentlyMuted = Boolean(state.status?.is_muted);
      const endpoint = currentlyMuted ? '/api/bot/resume' : '/api/bot/mute';
      const btn = $('#btn-toggle-mute');
      btn.disabled = true;
      try {
        const res = await apiFetch(endpoint, { method: 'POST' });
        if (state.status) state.status.is_muted = Boolean(res?.is_muted ?? !currentlyMuted);
        renderStatus(state.status);
        showToast(
          state.status?.is_muted
            ? 'Telegram bildirimleri susturuldu. Tarama arka planda devam eder.'
            : 'Telegram bildirimleri yeniden aktif edildi.',
          'success'
        );
      } catch (err) {
        showToast(`Bot durumu değiştirilemedi: ${err.message}`, 'error');
      } finally {
        btn.disabled = false;
      }
    });

    // Tarama Aralığı
    $('#scan-interval-select')?.addEventListener('change', async (e) => {
      const seconds = Number(e.target.value);
      if (!Number.isFinite(seconds) || seconds < 30) return;
      try {
        const res = await apiFetch('/api/bot/settings', {
          method: 'PATCH',
          body: JSON.stringify({ scan_interval_seconds: seconds }),
        });
        const mins = Math.round((res?.scan_interval_seconds || seconds) / 60);
        showToast(`Otomatik tarama aralığı ${mins} dakika olarak ayarlandı.`, 'success');
      } catch (err) {
        showToast(`Tarama aralığı güncellenemedi: ${err.message}`, 'error');
        if (state.status?.scan_interval_seconds) {
          e.target.value = String(state.status.scan_interval_seconds);
        }
      }
    });

    // Tek Linkle Hızlı Ürün Ekleme
    $('#quick-add-form')?.addEventListener('submit', async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      if (!FormValidation.validateForm(form)) return;

      const submitBtn = $('#btn-quick-add');
      const plusIcon = submitBtn.querySelector('.quick-add-plus');
      const spinner = submitBtn.querySelector('.spinner-inline');
      const label = $('#btn-quick-add-label');

      submitBtn.disabled = true;
      if (plusIcon) plusIcon.style.display = 'none';
      if (spinner) spinner.hidden = false;
      label.textContent = 'Amazon & Akakçe Çekiliyor...';

      const payload = {
        url: $('#quick-url').value.trim(),
        target_price: toNumber($('#quick-target-price').value) ?? 0,
        category_tag: $('#quick-category-tag').value.trim(),
      };

      try {
        const res = await apiFetch('/api/products', {
          method: 'POST',
          body: JSON.stringify(payload),
        });

        form.reset();
        FormValidation.resetFormState(form);

        if (res?.product) {
          const existingIdx = state.products.findIndex((p) => String(p.id) === String(res.product.id));
          if (existingIdx !== -1) state.products[existingIdx] = res.product;
          else state.products.unshift(res.product);
          renderProductsTable();
          selectTab('tab-products');
        } else {
          await loadProducts();
        }

        await loadStatus();

        if (res?.warning) {
          showToast(`Ürün eklendi (Not: ${res.warning})`, 'warning', 6000);
        } else {
          showToast(
            `"${res?.product?.name || 'Ürün'}" Amazon ve Akakçe verileriyle takip listesine eklendi!`,
            'success'
          );
        }
      } catch (err) {
        showToast(`Ürün eklenemedi: ${err.message}`, 'error', 5500);
      } finally {
        submitBtn.disabled = false;
        if (plusIcon) plusIcon.style.display = '';
        if (spinner) spinner.hidden = true;
        label.textContent = 'Otomatik Çek ve Ekle';
      }
    });

    // Modal içi Yenile butonu
    $('#modal-refresh-btn')?.addEventListener('click', (e) => {
      if (state.activeModalProductId) {
        refreshSingleProduct(state.activeModalProductId, e.currentTarget);
      }
    });
  }

  /* ==========================================================================
     Veri Yükleme & Otomatik Tarama Yoklaması (5 sn / 20 sn)
     ========================================================================== */
  async function loadStatus() {
    try {
      const data = await apiFetch('/api/status');
      const prevScanning = state.wasScanning;
      const nowScanning = Boolean(data?.is_scanning);
      state.wasScanning = nowScanning;

      renderStatus(data);

      // Tarama az önce bittiyse tüm listeleri otomatik yenile!
      if (prevScanning && !nowScanning) {
        await Promise.allSettled([loadProducts(), loadRules(), loadRejected(), loadNotifications()]);
        showToast(data?.last_scan_summary || 'Tarama tamamlandı, veriler güncellendi.', 'success');
      }

      schedulePolling(nowScanning);
      return data;
    } catch {
      const pill = $('#bot-status-pill');
      const text = $('#bot-status-text');
      if (pill && text) {
        pill.dataset.state = 'offline';
        text.textContent = 'Sunucu Bekleniyor';
      }
      schedulePolling(false);
      return null;
    }
  }

  async function loadProducts() {
    try {
      const data = await apiFetch('/api/products');
      state.products = Array.isArray(data?.products) ? data.products : [];
      renderProductsTable();
    } catch (err) {
      $('#products-tbody').innerHTML = `
        <tr class="empty-row">
          <td colspan="8"><div class="empty-state">⚠️ Ürünler yüklenemedi: ${escapeHtml(err.message)}</div></td>
        </tr>
      `;
    }
  }

  async function loadRules() {
    try {
      const data = await apiFetch('/api/rules');
      state.rules = Array.isArray(data?.rules) ? data.rules : [];
      const sample = state.rules.find(
        (r) => r.must_include_words !== null && r.must_include_words !== undefined
      );
      if (sample && typeof sample.must_include_words === 'string') {
        state.rulesWordFormat = 'string';
      } else {
        state.rulesWordFormat = 'array';
      }
      renderRules();
    } catch (err) {
      $('#rules-grid').innerHTML = `<div class="empty-state">⚠️ Kurallar yüklenemedi: ${escapeHtml(err.message)}</div>`;
    }
  }

  async function loadRejected() {
    try {
      const data = await apiFetch('/api/rejected');
      state.rejected = Array.isArray(data?.rejected) ? data.rejected : [];
      state.rejectedStats = data?.stats || null;
      renderRejected();
    } catch (err) {
      $('#rejected-tbody').innerHTML = `
        <tr class="empty-row">
          <td colspan="6"><div class="empty-state">⚠️ Elenen kayıtlar yüklenemedi: ${escapeHtml(err.message)}</div></td>
        </tr>
      `;
    }
  }

  async function loadNotifications() {
    try {
      const data = await apiFetch('/api/notifications');
      state.notifications = Array.isArray(data?.notifications) ? data.notifications : [];
      renderNotifications();
    } catch (err) {
      $('#notifications-tbody').innerHTML = `
        <tr class="empty-row">
          <td colspan="7"><div class="empty-state">⚠️ Bildirim geçmişi yüklenemedi: ${escapeHtml(err.message)}</div></td>
        </tr>
      `;
    }
  }

  function schedulePolling(isScanning) {
    window.clearTimeout(state.pollTimer);
    const delay = isScanning ? 5000 : 20000;
    state.pollTimer = window.setTimeout(() => {
      if (!document.hidden) {
        loadStatus();
      } else {
        schedulePolling(false);
      }
    }, delay);
  }

  /* ==========================================================================
     Başlatma
     ========================================================================== */
  async function bootstrap() {
    initTheme();
    initDialogs();
    initTabs();
    FormValidation.init();
    initSortableTable();
    priceChart.init();
    initHeaderAndQuickAdd();
    initProductTableEvents();
    initRulesEvents();
    initRejectedEvents();
    initTelegramCopyButtons();

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) loadStatus();
    });

    await Promise.allSettled([
      loadStatus(),
      loadProducts(),
      loadRules(),
      loadRejected(),
      loadNotifications(),
    ]);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrap);
  } else {
    bootstrap();
  }
})();
