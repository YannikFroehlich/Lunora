/* YFComponents – leichtgewichtige JS-Helfer (ohne Abhängigkeiten, CSP-sicher).
   - Setzt placeholder=" " für .yf-field Inputs/Textareas, damit Floating-Labels per CSS funktionieren.
   - Optionales Auto-Resize für <textarea class="yf-textarea" data-yf-autoresize>.
   - Eigener yfserver Date Picker für <input class="yf-input" type="date"> (abschaltbar mit data-yf-native). */
(() => {
  const MONTHS = [
    'Januar', 'Februar', 'März', 'April', 'Mai', 'Juni',
    'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember',
  ];
  const MONTHS_SHORT = ['Jan', 'Feb', 'Mär', 'Apr', 'Mai', 'Jun', 'Jul', 'Aug', 'Sep', 'Okt', 'Nov', 'Dez'];
  const WEEKDAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'];

  const pad2 = (n) => String(n).padStart(2, '0');
  const formatIso = (y, m, d) => `${y}-${pad2(m + 1)}-${pad2(d)}`;
  const formatDe = (iso) => {
    const p = parseIso(iso);
    return p ? `${pad2(p.d)}.${pad2(p.m + 1)}.${p.y}` : '—';
  };
  const parseIso = (str) => {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec((str || '').trim());
    if (!match) return null;
    const y = Number(match[1]);
    const m = Number(match[2]) - 1;
    const d = Number(match[3]);
    const dt = new Date(y, m, d);
    return dt.getFullYear() === y && dt.getMonth() === m && dt.getDate() === d ? { y, m, d } : null;
  };

  const parseTime = (str) => {
    const match = /^(\d{2}):(\d{2})/.exec((str || '').trim());
    if (!match) return null;
    const h = Number(match[1]);
    const m = Number(match[2]);
    return h >= 0 && h <= 23 && m >= 0 && m <= 59 ? { h, m } : null;
  };

  let activePicker = null;

  const pickerHost = (anchor) => anchor?.closest?.('dialog[open]') || document.body;

  const closeActivePicker = () => {
    if (!activePicker) return;
    activePicker.el.remove();
    activePicker.trigger.setAttribute('aria-expanded', 'false');
    document.removeEventListener('pointerdown', activePicker.onOutside, true);
    document.removeEventListener('keydown', activePicker.onKeydown, true);
    window.removeEventListener('resize', activePicker.reposition);
    window.removeEventListener('scroll', activePicker.reposition, true);
    activePicker = null;
  };

  const openDatePicker = (input, trigger) => {
    if (input.disabled || input.readOnly) return;
    if (activePicker && activePicker.input === input) {
      closeActivePicker();
      return;
    }
    closeActivePicker();

    const now = new Date();
    const today = { y: now.getFullYear(), m: now.getMonth(), d: now.getDate() };
    const selected = parseIso(input.value);
    let viewYear = selected ? selected.y : today.y;
    let viewMonth = selected ? selected.m : today.m;
    let mode = 'days'; // 'days' | 'months'

    const el = document.createElement('div');
    el.className = 'yf-datepicker';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', 'Datum auswählen');

    const position = () => {
      const rect = input.getBoundingClientRect();
      const pw = 288;
      const ph = el.offsetHeight || 310;
      let left = Math.min(Math.max(8, rect.right - pw), window.innerWidth - pw - 8);
      if (rect.width >= pw) left = Math.min(Math.max(8, rect.left), window.innerWidth - pw - 8);
      const spaceBelow = window.innerHeight - rect.bottom - 8;
      const top = spaceBelow >= ph || spaceBelow >= rect.top
        ? Math.min(rect.bottom + 6, window.innerHeight - ph - 8)
        : Math.max(8, rect.top - ph - 6);
      el.style.left = `${left}px`;
      el.style.top = `${top}px`;
    };

    const pickValue = (iso) => {
      input.value = iso;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      closeActivePicker();
      input.focus();
    };

    const isOutOfRange = (iso) => {
      if (input.min && iso < input.min) return true;
      if (input.max && iso > input.max) return true;
      return false;
    };

    const render = () => {
      el.innerHTML = '';

      const head = document.createElement('div');
      head.className = 'yf-dp-head';

      const prevBtn = document.createElement('button');
      prevBtn.type = 'button';
      prevBtn.className = 'yf-dp-nav';
      prevBtn.setAttribute('aria-label', mode === 'days' ? 'Vorheriger Monat' : 'Vorheriges Jahr');
      prevBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>';
      prevBtn.addEventListener('click', () => {
        if (mode === 'days') {
          viewMonth -= 1;
          if (viewMonth < 0) { viewMonth = 11; viewYear -= 1; }
        } else {
          viewYear -= 1;
        }
        render();
      });

      const titleBtn = document.createElement('button');
      titleBtn.type = 'button';
      titleBtn.className = 'yf-dp-title';
      titleBtn.textContent = mode === 'days' ? `${MONTHS[viewMonth]} ${viewYear}` : String(viewYear);
      titleBtn.addEventListener('click', () => {
        mode = mode === 'days' ? 'months' : 'days';
        render();
      });

      const nextBtn = document.createElement('button');
      nextBtn.type = 'button';
      nextBtn.className = 'yf-dp-nav';
      nextBtn.setAttribute('aria-label', mode === 'days' ? 'Nächster Monat' : 'Nächstes Jahr');
      nextBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>';
      nextBtn.addEventListener('click', () => {
        if (mode === 'days') {
          viewMonth += 1;
          if (viewMonth > 11) { viewMonth = 0; viewYear += 1; }
        } else {
          viewYear += 1;
        }
        render();
      });

      head.append(prevBtn, titleBtn, nextBtn);
      el.append(head);

      const currentSelected = parseIso(input.value);

      if (mode === 'months') {
        const monthsGrid = document.createElement('div');
        monthsGrid.className = 'yf-dp-months';
        MONTHS_SHORT.forEach((label, mIdx) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'yf-dp-month';
          if (currentSelected && currentSelected.y === viewYear && currentSelected.m === mIdx) {
            btn.classList.add('is-selected');
          }
          btn.textContent = label;
          btn.addEventListener('click', () => {
            viewMonth = mIdx;
            mode = 'days';
            render();
          });
          monthsGrid.append(btn);
        });
        el.append(monthsGrid);
      } else {
        const weekdays = document.createElement('div');
        weekdays.className = 'yf-dp-weekdays';
        WEEKDAYS.forEach((dayName) => {
          const span = document.createElement('span');
          span.textContent = dayName;
          weekdays.append(span);
        });
        el.append(weekdays);

        const grid = document.createElement('div');
        grid.className = 'yf-dp-grid';

        const firstDay = new Date(viewYear, viewMonth, 1);
        const startOffset = (firstDay.getDay() + 6) % 7; // Montag = 0
        const daysInMonth = new Date(viewYear, viewMonth + 1, 0).getDate();
        const prevMonthDays = new Date(viewYear, viewMonth, 0).getDate();

        for (let cell = 0; cell < 42; cell++) {
          let y = viewYear;
          let m = viewMonth;
          let d;
          let outside = false;
          if (cell < startOffset) {
            outside = true;
            m -= 1;
            if (m < 0) { m = 11; y -= 1; }
            d = prevMonthDays - startOffset + cell + 1;
          } else if (cell >= startOffset + daysInMonth) {
            outside = true;
            m += 1;
            if (m > 11) { m = 0; y += 1; }
            d = cell - startOffset - daysInMonth + 1;
          } else {
            d = cell - startOffset + 1;
          }

          const iso = formatIso(y, m, d);
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'yf-dp-day';
          if (outside) btn.classList.add('is-out');
          if (y === today.y && m === today.m && d === today.d) btn.classList.add('is-today');
          if (currentSelected && currentSelected.y === y && currentSelected.m === m && currentSelected.d === d) {
            btn.classList.add('is-selected');
          }
          btn.disabled = isOutOfRange(iso);
          btn.textContent = String(d);
          btn.addEventListener('click', () => pickValue(iso));
          grid.append(btn);
        }
        el.append(grid);
      }

      const foot = document.createElement('div');
      foot.className = 'yf-dp-foot';

      const todayBtn = document.createElement('button');
      todayBtn.type = 'button';
      todayBtn.className = 'yf-dp-action';
      todayBtn.textContent = 'Heute';
      const todayIso = formatIso(today.y, today.m, today.d);
      todayBtn.disabled = isOutOfRange(todayIso);
      todayBtn.addEventListener('click', () => pickValue(todayIso));

      const clearBtn = document.createElement('button');
      clearBtn.type = 'button';
      clearBtn.className = 'yf-dp-action';
      clearBtn.textContent = 'Löschen';
      clearBtn.addEventListener('click', () => pickValue(''));

      foot.append(todayBtn, clearBtn);
      el.append(foot);
      position();
    };

    const onOutside = (event) => {
      if (el.contains(event.target) || trigger.contains(event.target) || input.contains(event.target)) return;
      closeActivePicker();
    };

    const onKeydown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeActivePicker();
        input.focus();
      }
    };

    pickerHost(input).append(el);
    trigger.setAttribute('aria-expanded', 'true');
    activePicker = { input, trigger, el, onOutside, onKeydown, reposition: position };
    render();
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKeydown, true);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
  };

  const initDatePickers = (root = document) => {
    root.querySelectorAll('input.yf-input[type="date"]:not([data-yf-native])').forEach((input) => {
      if (input.dataset.yfDateBound === 'true') return;
      input.dataset.yfDateBound = 'true';

      const wrap = document.createElement('span');
      wrap.className = 'yf-date-wrap';
      input.parentNode.insertBefore(wrap, input);
      wrap.append(input);

      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.className = 'yf-date-trigger';
      trigger.setAttribute('aria-label', 'Kalender öffnen');
      trigger.setAttribute('aria-haspopup', 'dialog');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.disabled = input.disabled;
      trigger.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<rect x="3" y="4" width="18" height="18" rx="3"/>' +
        '<path d="M16 2v4M8 2v4M3 10h18"/>' +
        '</svg>';

      trigger.addEventListener('click', () => openDatePicker(input, trigger));
      input.addEventListener('keydown', (event) => {
        if (event.altKey && event.key === 'ArrowDown') {
          event.preventDefault();
          openDatePicker(input, trigger);
        }
      });

      // Synchronisiere disabled-Zustand, falls eine App input.disabled dynamisch umschaltet.
      new MutationObserver(() => {
        trigger.disabled = input.disabled;
        if (input.disabled && activePicker && activePicker.input === input) closeActivePicker();
      }).observe(input, { attributes: true, attributeFilter: ['disabled'] });

      wrap.append(trigger);
    });
  };

  const openDateRangePicker = (container, startInput, endInput, trigger) => {
    if ((startInput.disabled && endInput.disabled) || (startInput.readOnly && endInput.readOnly)) return;
    if (activePicker && activePicker.input === container) {
      closeActivePicker();
      return;
    }
    closeActivePicker();

    const now = new Date();
    const today = { y: now.getFullYear(), m: now.getMonth(), d: now.getDate() };
    const parsedStart = parseIso(startInput.value);
    const parsedEnd = parseIso(endInput.value);
    let viewYear = (parsedStart || parsedEnd || today).y;
    let viewMonth = (parsedStart || parsedEnd || today).m;
    let mode = 'days';
    let draftStart = startInput.value || '';
    let draftEnd = endInput.value || '';
    let pickingEnd = false;
    let hoverIso = '';

    const el = document.createElement('div');
    el.className = 'yf-datepicker';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', 'Zeitraum auswählen');

    const position = () => {
      const rect = container.getBoundingClientRect();
      const pw = 288;
      const ph = el.offsetHeight || 346;
      let left = Math.min(Math.max(8, rect.right - pw), window.innerWidth - pw - 8);
      if (rect.width >= pw) left = Math.min(Math.max(8, rect.left), window.innerWidth - pw - 8);
      const spaceBelow = window.innerHeight - rect.bottom - 8;
      const top = spaceBelow >= ph || spaceBelow >= rect.top
        ? Math.min(rect.bottom + 6, window.innerHeight - ph - 8)
        : Math.max(8, rect.top - ph - 6);
      el.style.left = `${left}px`;
      el.style.top = `${top}px`;
    };

    const commitRange = (s, e) => {
      startInput.value = s;
      endInput.value = e;
      startInput.dispatchEvent(new Event('input', { bubbles: true }));
      startInput.dispatchEvent(new Event('change', { bubbles: true }));
      endInput.dispatchEvent(new Event('input', { bubbles: true }));
      endInput.dispatchEvent(new Event('change', { bubbles: true }));
      closeActivePicker();
      startInput.focus();
    };

    const isOutOfRange = (iso) => {
      const min = startInput.min || endInput.min;
      const max = endInput.max || startInput.max;
      if (min && iso < min) return true;
      if (max && iso > max) return true;
      return false;
    };

    const updateHoverPreview = () => {
      if (!pickingEnd || !draftStart) return;
      const target = hoverIso || draftStart;
      const lo = target < draftStart ? target : draftStart;
      const hi = target < draftStart ? draftStart : target;
      el.querySelectorAll('.yf-dp-day[data-iso]').forEach((btn) => {
        const iso = btn.dataset.iso;
        const isStart = iso === lo;
        const isEnd = iso === hi;
        btn.classList.toggle('is-selected', isStart || isEnd);
        btn.classList.toggle('is-range-start', isStart);
        btn.classList.toggle('is-range-end', isEnd);
        btn.classList.toggle('is-in-range', iso > lo && iso < hi);
      });
    };

    const render = () => {
      el.innerHTML = '';

      const rangeBar = document.createElement('div');
      rangeBar.className = 'yf-dp-range-bar';
      const fromText = draftStart ? formatDe(draftStart) : 'Von';
      const toText = pickingEnd ? 'Bis wählen…' : (draftEnd ? formatDe(draftEnd) : 'Bis');
      rangeBar.innerHTML = `<strong>${fromText}</strong><span>–</span><strong>${toText}</strong>`;
      el.append(rangeBar);

      const head = document.createElement('div');
      head.className = 'yf-dp-head';

      const prevBtn = document.createElement('button');
      prevBtn.type = 'button';
      prevBtn.className = 'yf-dp-nav';
      prevBtn.setAttribute('aria-label', mode === 'days' ? 'Vorheriger Monat' : 'Vorheriges Jahr');
      prevBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>';
      prevBtn.addEventListener('click', () => {
        if (mode === 'days') {
          viewMonth -= 1;
          if (viewMonth < 0) { viewMonth = 11; viewYear -= 1; }
        } else {
          viewYear -= 1;
        }
        render();
      });

      const titleBtn = document.createElement('button');
      titleBtn.type = 'button';
      titleBtn.className = 'yf-dp-title';
      titleBtn.textContent = mode === 'days' ? `${MONTHS[viewMonth]} ${viewYear}` : String(viewYear);
      titleBtn.addEventListener('click', () => {
        mode = mode === 'days' ? 'months' : 'days';
        render();
      });

      const nextBtn = document.createElement('button');
      nextBtn.type = 'button';
      nextBtn.className = 'yf-dp-nav';
      nextBtn.setAttribute('aria-label', mode === 'days' ? 'Nächster Monat' : 'Nächstes Jahr');
      nextBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>';
      nextBtn.addEventListener('click', () => {
        if (mode === 'days') {
          viewMonth += 1;
          if (viewMonth > 11) { viewMonth = 0; viewYear += 1; }
        } else {
          viewYear += 1;
        }
        render();
      });

      head.append(prevBtn, titleBtn, nextBtn);
      el.append(head);

      if (mode === 'months') {
        const monthsGrid = document.createElement('div');
        monthsGrid.className = 'yf-dp-months';
        MONTHS_SHORT.forEach((label, mIdx) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'yf-dp-month';
          if (viewMonth === mIdx) btn.classList.add('is-selected');
          btn.textContent = label;
          btn.addEventListener('click', () => {
            viewMonth = mIdx;
            mode = 'days';
            render();
          });
          monthsGrid.append(btn);
        });
        el.append(monthsGrid);
      } else {
        const weekdays = document.createElement('div');
        weekdays.className = 'yf-dp-weekdays';
        WEEKDAYS.forEach((dayName) => {
          const span = document.createElement('span');
          span.textContent = dayName;
          weekdays.append(span);
        });
        el.append(weekdays);

        const grid = document.createElement('div');
        grid.className = 'yf-dp-grid';

        const firstDay = new Date(viewYear, viewMonth, 1);
        const startOffset = (firstDay.getDay() + 6) % 7;
        const daysInMonth = new Date(viewYear, viewMonth + 1, 0).getDate();
        const prevMonthDays = new Date(viewYear, viewMonth, 0).getDate();
        const lo = draftStart && draftEnd ? (draftStart <= draftEnd ? draftStart : draftEnd) : draftStart;
        const hi = draftStart && draftEnd ? (draftStart <= draftEnd ? draftEnd : draftStart) : '';

        for (let cell = 0; cell < 42; cell++) {
          let y = viewYear;
          let m = viewMonth;
          let d;
          let outside = false;
          if (cell < startOffset) {
            outside = true;
            m -= 1;
            if (m < 0) { m = 11; y -= 1; }
            d = prevMonthDays - startOffset + cell + 1;
          } else if (cell >= startOffset + daysInMonth) {
            outside = true;
            m += 1;
            if (m > 11) { m = 0; y += 1; }
            d = cell - startOffset - daysInMonth + 1;
          } else {
            d = cell - startOffset + 1;
          }

          const iso = formatIso(y, m, d);
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'yf-dp-day';
          btn.dataset.iso = iso;
          if (outside) btn.classList.add('is-out');
          if (y === today.y && m === today.m && d === today.d) btn.classList.add('is-today');
          if (lo && iso === lo) btn.classList.add('is-selected', 'is-range-start');
          if (hi && iso === hi) btn.classList.add('is-selected', 'is-range-end');
          if (lo && hi && iso > lo && iso < hi) btn.classList.add('is-in-range');
          btn.disabled = isOutOfRange(iso);
          btn.textContent = String(d);
          btn.addEventListener('pointerenter', () => {
            if (!pickingEnd) return;
            hoverIso = iso;
            updateHoverPreview();
          });
          btn.addEventListener('click', () => {
            if (!pickingEnd) {
              draftStart = iso;
              draftEnd = '';
              pickingEnd = true;
              hoverIso = iso;
              render();
            } else {
              const s = iso < draftStart ? iso : draftStart;
              const e = iso < draftStart ? draftStart : iso;
              commitRange(s, e);
            }
          });
          grid.append(btn);
        }
        el.append(grid);
      }

      const foot = document.createElement('div');
      foot.className = 'yf-dp-foot';

      const todayIso = formatIso(today.y, today.m, today.d);
      const todayBtn = document.createElement('button');
      todayBtn.type = 'button';
      todayBtn.className = 'yf-dp-action';
      todayBtn.textContent = 'Heute';
      todayBtn.disabled = isOutOfRange(todayIso);
      todayBtn.addEventListener('click', () => commitRange(todayIso, todayIso));

      const weekEndDate = new Date(today.y, today.m, today.d + 6);
      const weekEndIso = formatIso(weekEndDate.getFullYear(), weekEndDate.getMonth(), weekEndDate.getDate());
      const weekBtn = document.createElement('button');
      weekBtn.type = 'button';
      weekBtn.className = 'yf-dp-action';
      weekBtn.textContent = '7 Tage';
      weekBtn.disabled = isOutOfRange(todayIso) || isOutOfRange(weekEndIso);
      weekBtn.addEventListener('click', () => commitRange(todayIso, weekEndIso));

      const clearBtn = document.createElement('button');
      clearBtn.type = 'button';
      clearBtn.className = 'yf-dp-action';
      clearBtn.textContent = 'Löschen';
      clearBtn.addEventListener('click', () => commitRange('', ''));

      foot.append(todayBtn, weekBtn, clearBtn);
      el.append(foot);
      position();
    };

    const onOutside = (event) => {
      if (el.contains(event.target) || container.contains(event.target)) return;
      closeActivePicker();
    };

    const onKeydown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeActivePicker();
        startInput.focus();
      }
    };

    pickerHost(container).append(el);
    trigger.setAttribute('aria-expanded', 'true');
    activePicker = { input: container, trigger, el, onOutside, onKeydown, reposition: position };
    render();
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKeydown, true);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
  };

  const selectSelfAndAll = (root, selector) => {
    const result = [];
    if (root instanceof Element && root.matches(selector)) result.push(root);
    if (root && typeof root.querySelectorAll === 'function') {
      result.push(...root.querySelectorAll(selector));
    }
    return result;
  };

  const sortControllers = new WeakMap();

  const initDateRangePickers = (root = document) => {
    selectSelfAndAll(root, '.yf-daterange').forEach((container) => {
      if (container.dataset.yfDateRangeBound === 'true') return;
      const inputs = container.querySelectorAll('input[type="date"]');
      if (inputs.length < 2) return;
      container.dataset.yfDateRangeBound = 'true';

      const [startInput, endInput] = inputs;
      startInput.dataset.yfDateBound = 'true';
      endInput.dataset.yfDateBound = 'true';

      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.className = 'yf-date-trigger';
      trigger.setAttribute('aria-label', 'Zeitraum auswählen');
      trigger.setAttribute('aria-haspopup', 'dialog');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.disabled = startInput.disabled && endInput.disabled;
      trigger.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<rect x="3" y="4" width="18" height="18" rx="3"/>' +
        '<path d="M16 2v4M8 2v4M3 10h18"/>' +
        '</svg>';

      trigger.addEventListener('click', () => openDateRangePicker(container, startInput, endInput, trigger));
      [startInput, endInput].forEach((inp) => {
        inp.addEventListener('keydown', (event) => {
          if (event.altKey && event.key === 'ArrowDown') {
            event.preventDefault();
            openDateRangePicker(container, startInput, endInput, trigger);
          }
        });
      });

      const syncDisabled = () => {
        trigger.disabled = startInput.disabled && endInput.disabled;
        if (trigger.disabled && activePicker && activePicker.input === container) closeActivePicker();
      };
      const obs = new MutationObserver(syncDisabled);
      obs.observe(startInput, { attributes: true, attributeFilter: ['disabled'] });
      obs.observe(endInput, { attributes: true, attributeFilter: ['disabled'] });

      container.append(trigger);
    });
  };

  const openTimePicker = (input, trigger) => {
    if (input.disabled || input.readOnly) return;
    if (activePicker && activePicker.input === input) {
      closeActivePicker();
      return;
    }
    closeActivePicker();

    const now = new Date();
    const parsed = parseTime(input.value);
    let selH = parsed ? parsed.h : now.getHours();
    let selM = parsed ? parsed.m : Math.floor(now.getMinutes() / 5) * 5;

    const el = document.createElement('div');
    el.className = 'yf-timepicker';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', 'Uhrzeit auswählen');

    const position = () => {
      const rect = input.getBoundingClientRect();
      const pw = 224;
      const ph = el.offsetHeight || 280;
      let left = Math.min(Math.max(8, rect.right - pw), window.innerWidth - pw - 8);
      if (rect.width >= pw) left = Math.min(Math.max(8, rect.left), window.innerWidth - pw - 8);
      const spaceBelow = window.innerHeight - rect.bottom - 8;
      const top = spaceBelow >= ph || spaceBelow >= rect.top
        ? Math.min(rect.bottom + 6, window.innerHeight - ph - 8)
        : Math.max(8, rect.top - ph - 6);
      el.style.left = `${left}px`;
      el.style.top = `${top}px`;
    };

    const applyValue = (h, m) => {
      input.value = `${pad2(h)}:${pad2(m)}`;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    };

    const cols = document.createElement('div');
    cols.className = 'yf-tp-cols';

    const hourCol = document.createElement('div');
    const hourHead = document.createElement('div');
    hourHead.className = 'yf-tp-col-head';
    hourHead.textContent = 'Std';
    const hourList = document.createElement('div');
    hourList.className = 'yf-tp-list';

    const minCol = document.createElement('div');
    const minHead = document.createElement('div');
    minHead.className = 'yf-tp-col-head';
    minHead.textContent = 'Min';
    const minList = document.createElement('div');
    minList.className = 'yf-tp-list';

    const hourBtns = [];
    const minBtns = [];

    const syncSelection = () => {
      hourBtns.forEach((b, idx) => b.classList.toggle('is-selected', idx === selH));
      minBtns.forEach((b) => b.classList.toggle('is-selected', Number(b.dataset.min) === selM));
    };

    for (let h = 0; h < 24; h++) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'yf-tp-item';
      btn.textContent = pad2(h);
      btn.addEventListener('click', () => {
        selH = h;
        syncSelection();
        applyValue(selH, selM);
      });
      hourBtns.push(btn);
      hourList.append(btn);
    }

    const minutes = Array.from({ length: 12 }, (_, i) => i * 5);
    if (!minutes.includes(selM)) {
      minutes.push(selM);
      minutes.sort((a, b) => a - b);
    }

    minutes.forEach((m) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'yf-tp-item';
      btn.dataset.min = String(m);
      btn.textContent = pad2(m);
      btn.addEventListener('click', () => {
        selM = m;
        syncSelection();
        applyValue(selH, selM);
      });
      minBtns.push(btn);
      minList.append(btn);
    });

    hourCol.append(hourHead, hourList);
    minCol.append(minHead, minList);
    cols.append(hourCol, minCol);

    const foot = document.createElement('div');
    foot.className = 'yf-dp-foot';

    const nowBtn = document.createElement('button');
    nowBtn.type = 'button';
    nowBtn.className = 'yf-dp-action';
    nowBtn.textContent = 'Jetzt';
    nowBtn.addEventListener('click', () => {
      const t = new Date();
      selH = t.getHours();
      selM = t.getMinutes();
      applyValue(selH, selM);
      closeActivePicker();
      input.focus();
    });

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'yf-dp-action';
    clearBtn.textContent = 'Löschen';
    clearBtn.addEventListener('click', () => {
      input.value = '';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      closeActivePicker();
      input.focus();
    });

    const doneBtn = document.createElement('button');
    doneBtn.type = 'button';
    doneBtn.className = 'yf-dp-action';
    doneBtn.textContent = 'Fertig';
    doneBtn.addEventListener('click', () => {
      closeActivePicker();
      input.focus();
    });

    foot.append(nowBtn, clearBtn, doneBtn);
    el.append(cols, foot);

    const onOutside = (event) => {
      if (el.contains(event.target) || trigger.contains(event.target) || input.contains(event.target)) return;
      closeActivePicker();
    };

    const onKeydown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeActivePicker();
        input.focus();
      }
    };

    pickerHost(input).append(el);
    trigger.setAttribute('aria-expanded', 'true');
    activePicker = { input, trigger, el, onOutside, onKeydown, reposition: position };
    syncSelection();
    position();
    hourBtns[selH]?.scrollIntoView({ block: 'center' });
    minBtns.find((b) => Number(b.dataset.min) === selM)?.scrollIntoView({ block: 'center' });
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKeydown, true);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
  };

  const initTimePickers = (root = document) => {
    root.querySelectorAll('input.yf-input[type="time"]:not([data-yf-native])').forEach((input) => {
      if (input.dataset.yfTimeBound === 'true') return;
      input.dataset.yfTimeBound = 'true';

      const wrap = document.createElement('span');
      wrap.className = 'yf-time-wrap';
      input.parentNode.insertBefore(wrap, input);
      wrap.append(input);

      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.className = 'yf-time-trigger';
      trigger.setAttribute('aria-label', 'Uhrzeit auswählen');
      trigger.setAttribute('aria-haspopup', 'dialog');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.disabled = input.disabled;
      trigger.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<circle cx="12" cy="12" r="9"/>' +
        '<path d="M12 7v5l3 2"/>' +
        '</svg>';

      trigger.addEventListener('click', () => openTimePicker(input, trigger));
      input.addEventListener('keydown', (event) => {
        if (event.altKey && event.key === 'ArrowDown') {
          event.preventDefault();
          openTimePicker(input, trigger);
        }
      });

      new MutationObserver(() => {
        trigger.disabled = input.disabled;
        if (input.disabled && activePicker && activePicker.input === input) closeActivePicker();
      }).observe(input, { attributes: true, attributeFilter: ['disabled'] });

      wrap.append(trigger);
    });
  };

  const initFloatingLabels = (root = document) => {
    root.querySelectorAll('.yf-field :is(input, textarea):not([placeholder])').forEach((el) => {
      el.placeholder = ' ';
    });
  };

  const initAutoResize = (root = document) => {
    root.querySelectorAll('textarea[data-yf-autoresize]').forEach((textarea) => {
      if (textarea.dataset.yfAutoresizeBound === 'true') return;
      textarea.dataset.yfAutoresizeBound = 'true';
      const resize = () => {
        textarea.style.height = 'auto';
        textarea.style.height = `${textarea.scrollHeight}px`;
      };
      textarea.addEventListener('input', resize);
      resize();
    });
  };

  const initRanges = (root = document) => {
    root.querySelectorAll('input.yf-range[type="range"]').forEach((range) => {
      const sync = () => {
        const min = range.min === '' ? 0 : Number(range.min);
        const max = range.max === '' ? 100 : Number(range.max);
        const val = Number(range.value);
        const pct = max > min ? ((val - min) / (max - min)) * 100 : 0;
        range.style.setProperty('--yf-range-pct', `${Math.min(100, Math.max(0, pct))}%`);
      };
      sync();
      if (range.dataset.yfRangeBound === 'true') return;
      range.dataset.yfRangeBound = 'true';
      range.addEventListener('input', sync);
      range.addEventListener('change', sync);
      if (range.form) {
        range.form.addEventListener('reset', () => requestAnimationFrame(sync));
      }
    });
  };

  const initSortableTables = (root = document) => {
    const prefersReducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    selectSelfAndAll(root, 'table.yf-table').forEach((table) => {
      const tbody = table.tBodies[0];
      if (!tbody) return;
      Array.from(tbody.rows).forEach((row, idx) => {
        if (row.dataset.yfRowOrder === undefined) row.dataset.yfRowOrder = String(idx);
      });

      const applySort = (btn, nextDir) => {
        const th = btn.closest('th');
        if (!th) return;
        const colIdx = th.cellIndex;

        table.querySelectorAll('button.yf-sort').forEach((other) => {
          if (other !== btn) delete other.dataset.dir;
        });
        if (nextDir) btn.dataset.dir = nextDir;
        else delete btn.dataset.dir;
        table.dispatchEvent(new CustomEvent('yf:table-sort', { bubbles: true, detail: { btn, dir: nextDir } }));

        const rows = Array.from(tbody.rows);
        const beforeTop = new Map();
        if (!prefersReducedMotion) {
          rows.forEach((row) => {
            if (!row.hidden) beforeTop.set(row, row.getBoundingClientRect().top);
          });
        }

        if (!nextDir) {
          rows.sort((a, b) => Number(a.dataset.yfRowOrder || 0) - Number(b.dataset.yfRowOrder || 0));
        } else {
          const numeric = btn.dataset.yfSort === 'number';
          const cellSortValue = (cell) => {
            if (!cell) return '';
            if (cell.dataset.sort !== undefined) return cell.dataset.sort.trim();
            const sel = cell.querySelector('select');
            if (sel) return (sel.selectedOptions[0]?.textContent || sel.value || '').trim();
            const inputs = cell.querySelectorAll('input:not([type="checkbox"]):not([type="radio"])');
            if (inputs.length > 0) return Array.from(inputs).map((i) => i.value).join(' ').trim();
            return (cell.textContent || '').trim();
          };
          rows.sort((a, b) => {
            const av = cellSortValue(a.cells[colIdx]);
            const bv = cellSortValue(b.cells[colIdx]);
            const cmp = numeric
              ? (parseFloat(av.replace(',', '.')) || 0) - (parseFloat(bv.replace(',', '.')) || 0)
              : av.localeCompare(bv, 'de', { numeric: true, sensitivity: 'base' });
            return nextDir === 'asc' ? cmp : -cmp;
          });
        }

        rows.forEach((row) => tbody.append(row));

        // FLIP-Animation für weiches Gleiten der Zeilen an ihre neue Position
        if (!prefersReducedMotion) {
          rows.forEach((row) => {
            const oldTop = beforeTop.get(row);
            if (oldTop === undefined || row.hidden) return;
            const delta = oldTop - row.getBoundingClientRect().top;
            if (Math.abs(delta) < 0.5) return;
            row.style.transition = 'none';
            row.style.transform = `translateY(${delta}px)`;
            row.getBoundingClientRect();
            row.style.transition = 'transform 320ms var(--yf-ease)';
            row.style.transform = '';
            const cleanup = () => {
              row.style.transition = '';
              row.removeEventListener('transitionend', cleanup);
            };
            row.addEventListener('transitionend', cleanup);
          });
        }
      };

      sortControllers.set(table, { applySort });

      table.querySelectorAll('button.yf-sort[data-yf-sort]').forEach((btn) => {
        if (btn.dataset.yfSortBound === 'true') return;
        btn.dataset.yfSortBound = 'true';
        if (!btn.querySelector('.yf-sort-icon')) {
          const icon = document.createElement('span');
          icon.className = 'yf-sort-icon';
          icon.setAttribute('aria-hidden', 'true');
          icon.innerHTML =
            '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
            '<path class="yf-sort-up" d="M4.5 6.25 8 2.75l3.5 3.5"/>' +
            '<path class="yf-sort-down" d="M4.5 9.75 8 13.25l3.5-3.5"/>' +
            '</svg>';
          btn.append(icon);
        }
        btn.addEventListener('click', () => {
          // 3 Stufen: deaktiviert -> desc (absteigend) -> asc (aufsteigend) -> deaktiviert
          const current = btn.dataset.dir || '';
          const nextDir = current === '' ? 'desc' : current === 'desc' ? 'asc' : '';
          applySort(btn, nextDir);
        });
      });
    });
  };

  const initTableRowActions = (root = document) => {
    const interactive = 'a, button, input, select, textarea, label, .yf-date-wrap, .yf-time-wrap, .yf-daterange, .yf-select-wrap';
    const rows = selectSelfAndAll(root, 'tr[data-yf-row-action]').filter((row) => row.closest('table.yf-table tbody'));
    rows.forEach((row) => {
      if (row.dataset.yfRowActionBound === 'true') return;
      row.dataset.yfRowActionBound = 'true';
      if (!row.hasAttribute('tabindex')) row.tabIndex = 0;

      const trigger = () => {
        const action = row.dataset.yfRowAction || 'event';
        const href = row.dataset.yfHref || '';
        if (action === 'select') {
          const cb = row.querySelector('input[type="checkbox"]');
          if (cb) {
            cb.checked = !cb.checked;
            cb.dispatchEvent(new Event('change', { bubbles: true }));
          } else {
            row.classList.toggle('is-selected');
          }
          return;
        }
        if (action === 'href' && href) {
          window.location.assign(href);
          return;
        }
        if (action === 'tab' && href) {
          window.open(href, '_blank', 'noopener,noreferrer');
          return;
        }
        row.dispatchEvent(
          new CustomEvent('yf:row-action', {
            bubbles: true,
            detail: { row, action, value: row.dataset.yfValue || '' },
          }),
        );
      };

      row.addEventListener('click', (event) => {
        if (event.target.closest(interactive)) return;
        trigger();
      });
      row.addEventListener('keydown', (event) => {
        if (event.target !== row) return;
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          trigger();
        }
      });
    });
  };

  const initTableFilters = (root = document) => {
    selectSelfAndAll(root, 'table.yf-table').forEach((table) => {
      const filterRow = table.tHead?.querySelector('tr.yf-table-filters');
      const tbody = table.tBodies[0];
      if (!filterRow || !tbody || filterRow.dataset.yfFiltersBound === 'true') return;
      filterRow.dataset.yfFiltersBound = 'true';

      const applyFilters = () => {
        const filters = [];
        Array.from(filterRow.cells).forEach((th, colIdx) => {
          const range = th.querySelector('.yf-daterange');
          if (range) {
            const inputs = range.querySelectorAll('input[type="date"]');
            const from = inputs[0]?.value?.trim() || '';
            const to = inputs[1]?.value?.trim() || '';
            if (from || to) filters.push({ colIdx, type: 'daterange', from, to });
            return;
          }
          const dateInput = th.querySelector('input[type="date"]');
          if (dateInput) {
            const val = dateInput.value.trim();
            if (val) filters.push({ colIdx, type: 'date', val });
            return;
          }
          const select = th.querySelector('select');
          if (select) {
            const val = select.value.trim().toLowerCase();
            if (val) filters.push({ colIdx, type: 'select', val });
            return;
          }
          const input = th.querySelector('input:not([type="checkbox"]):not([type="radio"])');
          if (input) {
            const val = input.value.trim().toLowerCase();
            if (val) filters.push({ colIdx, type: input.dataset.yfFilter || 'text', val });
          }
        });

        let visible = 0;
        const rows = Array.from(tbody.rows);
        rows.forEach((row) => {
          const match = filters.every((f) => {
            const cell = row.cells[f.colIdx];
            if (!cell) return false;
            const raw = (cell.dataset.filter ?? cell.dataset.sort ?? cell.textContent ?? '').trim();
            const text = (cell.textContent || '').trim().toLowerCase();
            if (f.type === 'daterange') {
              if (!raw) return false;
              if (f.from && raw < f.from) return false;
              if (f.to && raw > f.to) return false;
              return true;
            }
            if (f.type === 'date') {
              return raw === f.val;
            }
            if (f.type === 'select') {
              return raw.toLowerCase() === f.val || text === f.val;
            }
            if (f.type === 'min') {
              const num = parseFloat(raw.replace(',', '.'));
              const limit = parseFloat(f.val.replace(',', '.'));
              return !Number.isNaN(num) && !Number.isNaN(limit) ? num >= limit : true;
            }
            return text.includes(f.val) || raw.toLowerCase().includes(f.val);
          });
          row.hidden = !match;
          if (match) visible += 1;
        });

        table.dispatchEvent(
          new CustomEvent('yf:table-filter', {
            bubbles: true,
            detail: { visible, total: rows.length, activeCount: filters.length },
          }),
        );
      };

      const syncMobileToggle = () => {
        const expanded = !filterRow.classList.contains('is-collapsed');
        const wrapToggle = table.closest('.yf-table-wrap')?.querySelector('.yf-table-mobile-filter');
        if (wrapToggle) {
          wrapToggle.setAttribute('aria-expanded', String(expanded));
          wrapToggle.classList.toggle('is-active', expanded);
        }
      };

      table.addEventListener('yf:table-filter', (e) => {
        const count = e.detail?.activeCount || 0;
        const wrapBadge = table.closest('.yf-table-wrap')?.querySelector('.yf-table-mobile-filter .yf-filter-count');
        if (wrapBadge) wrapBadge.textContent = count > 0 ? String(count) : '';
      });

      syncMobileToggle();
      filterRow.addEventListener('input', applyFilters);
      filterRow.addEventListener('change', applyFilters);
    });
  };

  const initTableMobileBar = (root = document) => {
    selectSelfAndAll(root, 'table.yf-table.is-stacked').forEach((table) => {
      const wrap = table.parentElement;
      if (!wrap || !wrap.classList.contains('yf-table-wrap') || wrap.querySelector(':scope > .yf-table-mobile-bar')) return;

      const sortBtns = Array.from(table.querySelectorAll('thead tr:not(.yf-table-filters) button.yf-sort'));
      const filterRow = table.tHead?.querySelector('tr.yf-table-filters');
      if (sortBtns.length === 0 && !filterRow) return;

      const bar = document.createElement('div');
      bar.className = 'yf-table-mobile-bar';

      if (sortBtns.length > 0) {
        const sortBox = document.createElement('div');
        sortBox.className = 'yf-table-mobile-sort';

        const selWrap = document.createElement('span');
        selWrap.className = 'yf-select-wrap';
        const sel = document.createElement('select');
        sel.className = 'yf-select';
        sel.setAttribute('aria-label', 'Tabelle sortieren');

        const defaultOpt = document.createElement('option');
        defaultOpt.value = '';
        defaultOpt.textContent = 'Sortieren…';
        sel.append(defaultOpt);

        sortBtns.forEach((btn, idx) => {
          const opt = document.createElement('option');
          opt.value = String(idx);
          opt.textContent = `Sort: ${btn.textContent.trim()}`;
          sel.append(opt);
        });
        selWrap.append(sel);

        const dirBtn = document.createElement('button');
        dirBtn.type = 'button';
        dirBtn.className = 'yf-table-mobile-dir';
        dirBtn.disabled = true;
        dirBtn.setAttribute('aria-label', 'Sortierrichtung wechseln');
        const arrowDown = '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3v10M4.5 9.5 8 13l3.5-3.5"/></svg>';
        const arrowUp = '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8 13V3M4.5 6.5 8 3l3.5 3.5"/></svg>';
        dirBtn.innerHTML = arrowDown;

        const syncSortUi = () => {
          const activeIdx = sortBtns.findIndex((b) => b.dataset.dir);
          if (activeIdx === -1) {
            sel.value = '';
            dirBtn.disabled = true;
            dirBtn.classList.remove('is-active');
            dirBtn.innerHTML = arrowDown;
          } else {
            const dir = sortBtns[activeIdx].dataset.dir;
            sel.value = String(activeIdx);
            dirBtn.disabled = false;
            dirBtn.classList.add('is-active');
            dirBtn.innerHTML = dir === 'asc' ? arrowUp : arrowDown;
            dirBtn.setAttribute('aria-label', dir === 'asc' ? 'Aufsteigend sortiert' : 'Absteigend sortiert');
          }
        };

        sel.addEventListener('change', () => {
          const ctrl = sortControllers.get(table);
          if (sel.value === '') {
            const active = sortBtns.find((b) => b.dataset.dir);
            if (active && ctrl) ctrl.applySort(active, '');
            return;
          }
          const target = sortBtns[Number(sel.value)];
          if (target && !target.dataset.dir && ctrl) ctrl.applySort(target, 'desc');
        });

        dirBtn.addEventListener('click', () => {
          const ctrl = sortControllers.get(table);
          const active = sortBtns.find((b) => b.dataset.dir);
          if (!active || !ctrl) return;
          // Auf Mobil wechselt der Pfeil-Button direkt zwischen desc und asc (Aus über das Dropdown).
          ctrl.applySort(active, active.dataset.dir === 'asc' ? 'desc' : 'asc');
        });

        table.addEventListener('yf:table-sort', syncSortUi);
        sortBox.append(selWrap, dirBtn);
        bar.append(sortBox);
      }

      if (filterRow) {
        const filterBtn = document.createElement('button');
        filterBtn.type = 'button';
        filterBtn.className = 'yf-table-mobile-filter';
        filterBtn.setAttribute('aria-expanded', String(!filterRow.classList.contains('is-collapsed')));
        filterBtn.classList.toggle('is-active', !filterRow.classList.contains('is-collapsed'));
        filterBtn.innerHTML =
          '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
          '<path d="M4 6h16M7 12h10M10 18h4"/></svg>' +
          '<span>Filter</span><span class="yf-filter-count"></span>';
        filterBtn.addEventListener('click', () => {
          filterRow.classList.toggle('is-collapsed');
          const expanded = !filterRow.classList.contains('is-collapsed');
          filterBtn.setAttribute('aria-expanded', String(expanded));
          filterBtn.classList.toggle('is-active', expanded);
        });
        bar.append(filterBtn);
      }

      wrap.insertBefore(bar, table);
    });
  };

  const modalReturnFocus = new WeakMap();
  let activeModal = null;

  const resolveModalEl = (target) => {
    if (typeof target === 'string') return document.getElementById(target) || document.querySelector(target);
    return target instanceof Element ? target : null;
  };

  const closeModal = (target = activeModal) => {
    const backdrop = resolveModalEl(target);
    if (!backdrop || backdrop.hidden) return;
    backdrop.hidden = true;
    if (activeModal === backdrop) activeModal = null;
    backdrop.dispatchEvent(new CustomEvent('yf:modal-close', { bubbles: true }));
    const prevFocus = modalReturnFocus.get(backdrop);
    if (prevFocus && typeof prevFocus.focus === 'function' && prevFocus.isConnected) {
      prevFocus.focus();
    }
    modalReturnFocus.delete(backdrop);
  };

  const openModal = (target, triggerEl = document.activeElement) => {
    const backdrop = resolveModalEl(target);
    if (!backdrop) return;
    if (activeModal && activeModal !== backdrop) closeModal(activeModal);
    if (triggerEl instanceof Element) modalReturnFocus.set(backdrop, triggerEl);
    backdrop.hidden = false;
    activeModal = backdrop;
    backdrop.dispatchEvent(new CustomEvent('yf:modal-open', { bubbles: true }));
    const focusTarget =
      backdrop.querySelector('[autofocus]') ||
      backdrop.querySelector('input:not([type="hidden"]):not(:disabled), select:not(:disabled), textarea:not(:disabled)') ||
      backdrop.querySelector('button:not(:disabled)') ||
      backdrop.querySelector('.yf-modal');
    if (focusTarget instanceof HTMLElement) {
      if (!focusTarget.hasAttribute('tabindex') && focusTarget.classList.contains('yf-modal')) {
        focusTarget.tabIndex = -1;
      }
      focusTarget.focus();
    }
  };

  const initModals = (root = document) => {
    selectSelfAndAll(root, '.yf-modal-backdrop').forEach((backdrop) => {
      if (backdrop.dataset.yfModalBound === 'true') return;
      backdrop.dataset.yfModalBound = 'true';
      backdrop.addEventListener('click', (event) => {
        if (event.target === backdrop) closeModal(backdrop);
      });
      backdrop.querySelectorAll('[data-yf-modal-close]').forEach((btn) => {
        btn.addEventListener('click', () => closeModal(backdrop));
      });
    });

    selectSelfAndAll(root, '[data-yf-modal-open]').forEach((trigger) => {
      if (trigger.dataset.yfModalOpenBound === 'true') return;
      trigger.dataset.yfModalOpenBound = 'true';
      trigger.addEventListener('click', () => {
        openModal(trigger.dataset.yfModalOpen, trigger);
      });
    });
  };

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && activeModal && !activeModal.hidden) {
      event.preventDefault();
      closeModal(activeModal);
    }
  });

  const toast = (message, { variant = '', duration = 2600 } = {}) => {
    let stack = document.querySelector('.yf-toast-stack');
    if (!stack) {
      stack = document.createElement('div');
      stack.className = 'yf-toast-stack';
      stack.setAttribute('role', 'status');
      stack.setAttribute('aria-live', 'polite');
      document.body.append(stack);
    }
    const item = document.createElement('div');
    item.className = 'yf-toast';
    if (variant === 'ok' || variant === 'warn' || variant === 'bad') {
      item.classList.add(`is-${variant}`);
    }
    item.textContent = String(message ?? '');
    stack.append(item);
    requestAnimationFrame(() => item.classList.add('is-show'));
    const dismiss = () => {
      item.classList.remove('is-show');
      setTimeout(() => item.remove(), 260);
    };
    if (duration > 0) setTimeout(dismiss, duration);
    return { el: item, dismiss };
  };

  const parseDateTime = (str) => {
    const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec((str || '').trim());
    if (!match) return null;
    const d = parseIso(`${match[1]}-${match[2]}-${match[3]}`);
    const t = parseTime(`${match[4]}:${match[5]}`);
    return d && t ? { ...d, ...t } : null;
  };

  const openDateTimePicker = (input, trigger) => {
    if (input.disabled || input.readOnly) return;
    if (activePicker && activePicker.input === input) {
      closeActivePicker();
      return;
    }
    closeActivePicker();

    const now = new Date();
    const today = { y: now.getFullYear(), m: now.getMonth(), d: now.getDate() };
    const parsed = parseDateTime(input.value);
    let selDate = parsed ? { y: parsed.y, m: parsed.m, d: parsed.d } : null;
    let selHour = parsed ? parsed.h : 9;
    let selMin = parsed ? parsed.m : 0;
    let viewYear = selDate ? selDate.y : today.y;
    let viewMonth = selDate ? selDate.m : today.m;

    const el = document.createElement('div');
    el.className = 'yf-datepicker yf-datetimepicker';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', 'Datum und Uhrzeit auswählen');

    const position = () => {
      const rect = input.getBoundingClientRect();
      const pw = 300;
      const ph = el.offsetHeight || 360;
      let left = Math.min(Math.max(8, rect.right - pw), window.innerWidth - pw - 8);
      if (rect.width >= pw) left = Math.min(Math.max(8, rect.left), window.innerWidth - pw - 8);
      const spaceBelow = window.innerHeight - rect.bottom - 8;
      const top =
        spaceBelow >= ph || spaceBelow >= rect.top
          ? Math.min(rect.bottom + 6, window.innerHeight - ph - 8)
          : Math.max(8, rect.top - ph - 6);
      el.style.left = `${left}px`;
      el.style.top = `${top}px`;
    };

    const commit = () => {
      if (!selDate) selDate = { ...today };
      input.value = `${formatIso(selDate.y, selDate.m, selDate.d)}T${pad2(selHour)}:${pad2(selMin)}`;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    };

    const render = () => {
      el.innerHTML = '';

      const head = document.createElement('div');
      head.className = 'yf-dp-head';

      const prevBtn = document.createElement('button');
      prevBtn.type = 'button';
      prevBtn.className = 'yf-dp-nav';
      prevBtn.setAttribute('aria-label', 'Vorheriger Monat');
      prevBtn.innerHTML =
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>';
      prevBtn.addEventListener('click', () => {
        viewMonth -= 1;
        if (viewMonth < 0) { viewMonth = 11; viewYear -= 1; }
        render();
      });

      const title = document.createElement('span');
      title.className = 'yf-dp-title';
      title.textContent = `${MONTHS[viewMonth]} ${viewYear}`;

      const nextBtn = document.createElement('button');
      nextBtn.type = 'button';
      nextBtn.className = 'yf-dp-nav';
      nextBtn.setAttribute('aria-label', 'Nächster Monat');
      nextBtn.innerHTML =
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>';
      nextBtn.addEventListener('click', () => {
        viewMonth += 1;
        if (viewMonth > 11) { viewMonth = 0; viewYear += 1; }
        render();
      });

      head.append(prevBtn, title, nextBtn);
      el.append(head);

      const wk = document.createElement('div');
      wk.className = 'yf-dp-weekdays';
      WEEKDAYS.forEach((day) => {
        const s = document.createElement('span');
        s.textContent = day;
        wk.append(s);
      });
      el.append(wk);

      const grid = document.createElement('div');
      grid.className = 'yf-dp-grid';
      const firstOfMonth = new Date(viewYear, viewMonth, 1);
      const startOffset = (firstOfMonth.getDay() + 6) % 7;
      const daysInMonth = new Date(viewYear, viewMonth + 1, 0).getDate();
      const daysInPrev = new Date(viewYear, viewMonth, 0).getDate();

      for (let cell = 0; cell < 42; cell += 1) {
        let y = viewYear;
        let m = viewMonth;
        let d;
        let outside = false;
        if (cell < startOffset) {
          d = daysInPrev - startOffset + cell + 1;
          m -= 1;
          if (m < 0) { m = 11; y -= 1; }
          outside = true;
        } else if (cell >= startOffset + daysInMonth) {
          d = cell - startOffset - daysInMonth + 1;
          m += 1;
          if (m > 11) { m = 0; y += 1; }
          outside = true;
        } else {
          d = cell - startOffset + 1;
        }
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'yf-dp-day';
        if (outside) btn.classList.add('is-out');
        if (y === today.y && m === today.m && d === today.d) btn.classList.add('is-today');
        if (selDate && selDate.y === y && selDate.m === m && selDate.d === d) btn.classList.add('is-selected');
        btn.textContent = String(d);
        btn.addEventListener('click', () => {
          selDate = { y, m, d };
          viewYear = y;
          viewMonth = m;
          commit();
          render();
        });
        grid.append(btn);
      }
      el.append(grid);

      const timeRow = document.createElement('div');
      timeRow.className = 'yf-dt-time';
      const timeLabel = document.createElement('span');
      timeLabel.textContent = 'Uhrzeit';

      const timeInputs = document.createElement('div');
      timeInputs.className = 'yf-dt-time-inputs';

      const hourSel = document.createElement('select');
      hourSel.setAttribute('aria-label', 'Stunde');
      for (let h = 0; h < 24; h += 1) {
        const opt = document.createElement('option');
        opt.value = String(h);
        opt.textContent = pad2(h);
        if (h === selHour) opt.selected = true;
        hourSel.append(opt);
      }
      hourSel.addEventListener('change', () => {
        selHour = Number(hourSel.value);
        commit();
      });

      const sep = document.createElement('span');
      sep.textContent = ':';

      const minSel = document.createElement('select');
      minSel.setAttribute('aria-label', 'Minute');
      const minutes = new Set();
      for (let mn = 0; mn < 60; mn += 5) minutes.add(mn);
      minutes.add(selMin);
      Array.from(minutes)
        .sort((a, b) => a - b)
        .forEach((mn) => {
          const opt = document.createElement('option');
          opt.value = String(mn);
          opt.textContent = pad2(mn);
          if (mn === selMin) opt.selected = true;
          minSel.append(opt);
        });
      minSel.addEventListener('change', () => {
        selMin = Number(minSel.value);
        commit();
      });

      timeInputs.append(hourSel, sep, minSel);
      timeRow.append(timeLabel, timeInputs);
      el.append(timeRow);

      const foot = document.createElement('div');
      foot.className = 'yf-dp-foot';

      const nowBtn = document.createElement('button');
      nowBtn.type = 'button';
      nowBtn.className = 'yf-dp-action';
      nowBtn.textContent = 'Jetzt';
      nowBtn.addEventListener('click', () => {
        const current = new Date();
        selDate = { y: current.getFullYear(), m: current.getMonth(), d: current.getDate() };
        selHour = current.getHours();
        selMin = current.getMinutes();
        viewYear = selDate.y;
        viewMonth = selDate.m;
        commit();
        closeActivePicker();
        input.focus();
      });

      const clearBtn = document.createElement('button');
      clearBtn.type = 'button';
      clearBtn.className = 'yf-dp-action';
      clearBtn.textContent = 'Löschen';
      clearBtn.addEventListener('click', () => {
        input.value = '';
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
        closeActivePicker();
        input.focus();
      });

      const doneBtn = document.createElement('button');
      doneBtn.type = 'button';
      doneBtn.className = 'yf-dp-action';
      doneBtn.textContent = 'Fertig';
      doneBtn.addEventListener('click', () => {
        closeActivePicker();
        input.focus();
      });

      foot.append(nowBtn, clearBtn, doneBtn);
      el.append(foot);
      position();
    };

    const onOutside = (event) => {
      if (el.contains(event.target) || trigger.contains(event.target) || input.contains(event.target)) return;
      closeActivePicker();
    };
    const onKeydown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeActivePicker();
        input.focus();
      }
    };

    pickerHost(input).append(el);
    trigger.setAttribute('aria-expanded', 'true');
    activePicker = { input, trigger, el, onOutside, onKeydown, reposition: position };
    render();
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKeydown, true);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
  };

  const initDateTimePickers = (root = document) => {
    selectSelfAndAll(root, 'input.yf-input[type="datetime-local"]:not([data-yf-native])').forEach((input) => {
      if (input.dataset.yfDateTimeBound === 'true') return;
      input.dataset.yfDateTimeBound = 'true';

      const wrap = document.createElement('span');
      wrap.className = 'yf-datetime-wrap';
      input.parentNode.insertBefore(wrap, input);
      wrap.append(input);

      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.className = 'yf-date-trigger';
      trigger.setAttribute('aria-label', 'Datum und Uhrzeit wählen');
      trigger.setAttribute('aria-haspopup', 'dialog');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.disabled = input.disabled;
      trigger.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<rect x="3" y="4" width="18" height="18" rx="3"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>';

      trigger.addEventListener('click', () => openDateTimePicker(input, trigger));
      input.addEventListener('keydown', (event) => {
        if (event.altKey && event.key === 'ArrowDown') {
          event.preventDefault();
          openDateTimePicker(input, trigger);
        }
      });

      new MutationObserver(() => {
        trigger.disabled = input.disabled;
        if (input.disabled && activePicker && activePicker.input === input) closeActivePicker();
      }).observe(input, { attributes: true, attributeFilter: ['disabled'] });

      wrap.append(trigger);
    });
  };

  const normSearch = (str) =>
    String(str || '')
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase();

  const initComboboxes = (root = document) => {
    selectSelfAndAll(root, '.yf-combobox').forEach((box) => {
      if (box.dataset.yfComboboxBound === 'true') return;
      box.dataset.yfComboboxBound = 'true';

      const input = box.querySelector('input[role="combobox"]');
      const list = box.querySelector('.yf-combobox-list');
      if (!input || !list) return;

      let emptyEl = list.querySelector('.yf-combobox-empty');
      if (!emptyEl) {
        emptyEl = document.createElement('li');
        emptyEl.className = 'yf-combobox-empty';
        emptyEl.textContent = 'Kein Treffer.';
        emptyEl.hidden = true;
        list.append(emptyEl);
      }

      const options = () => Array.from(list.querySelectorAll('.yf-combobox-option'));
      const visibleOptions = () => options().filter((opt) => !opt.hidden);

      const setActive = (opt) => {
        options().forEach((item) => item.setAttribute('aria-selected', item === opt ? 'true' : 'false'));
        if (opt) {
          if (!opt.id) opt.id = `yf-cb-${Math.random().toString(36).slice(2, 8)}`;
          input.setAttribute('aria-activedescendant', opt.id);
          opt.scrollIntoView({ block: 'nearest' });
        } else {
          input.removeAttribute('aria-activedescendant');
        }
      };

      const open = () => {
        list.hidden = false;
        input.setAttribute('aria-expanded', 'true');
      };

      const close = () => {
        list.hidden = true;
        input.setAttribute('aria-expanded', 'false');
        setActive(null);
      };

      const filter = () => {
        const words = normSearch(input.value).split(/\s+/).filter(Boolean);
        let shown = 0;
        options().forEach((opt) => {
          const hay = normSearch(opt.dataset.yfSearch || opt.textContent);
          const match = words.every((w) => hay.includes(w));
          opt.hidden = !match;
          if (match) shown += 1;
        });
        emptyEl.hidden = shown > 0;
        const active = list.querySelector('.yf-combobox-option[aria-selected="true"]');
        if (active && active.hidden) setActive(null);
      };

      const pick = (opt) => {
        if (!opt) return;
        const val = opt.dataset.yfValue ?? opt.textContent.trim();
        input.value = val;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
        box.dispatchEvent(new CustomEvent('yf:combobox-select', { bubbles: true, detail: { value: val, option: opt } }));
        close();
        input.focus();
      };

      input.addEventListener('focus', () => { filter(); open(); });
      input.addEventListener('input', () => { filter(); open(); });
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && !list.hidden) {
          event.preventDefault();
          close();
          return;
        }
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          if (list.hidden) { filter(); open(); }
          const vis = visibleOptions();
          if (!vis.length) return;
          const active = list.querySelector('.yf-combobox-option[aria-selected="true"]');
          const idx = vis.indexOf(active);
          const next = event.key === 'ArrowDown'
            ? vis[(idx + 1) % vis.length]
            : vis[(idx <= 0 ? vis.length : idx) - 1];
          setActive(next);
          return;
        }
        if (event.key === 'Enter' && !list.hidden) {
          const active = list.querySelector('.yf-combobox-option[aria-selected="true"]');
          if (active) {
            event.preventDefault();
            pick(active);
          }
        }
      });

      list.addEventListener('mousedown', (event) => {
        const opt = event.target.closest('.yf-combobox-option');
        if (opt) {
          event.preventDefault();
          pick(opt);
        }
      });

      document.addEventListener('pointerdown', (event) => {
        if (!list.hidden && !box.contains(event.target)) close();
      });
    });
  };

  const initMultiSelects = (root = document) => {
    selectSelfAndAll(root, 'details.yf-multiselect').forEach((ms) => {
      if (ms.dataset.yfMultiBound === 'true') return;
      ms.dataset.yfMultiBound = 'true';

      const trigger = ms.querySelector('.yf-multiselect-trigger');
      const labelTarget = trigger?.querySelector('[data-yf-multiselect-label]') || trigger;
      const placeholder = ms.dataset.yfPlaceholder || labelTarget?.textContent?.trim() || 'Auswählen…';

      const sync = () => {
        if (!labelTarget) return;
        const checked = Array.from(ms.querySelectorAll('input[type="checkbox"]:checked'));
        if (!checked.length) {
          labelTarget.textContent = placeholder;
        } else if (checked.length <= 2) {
          labelTarget.textContent = checked
            .map((cb) => cb.closest('label')?.textContent?.trim() || cb.value)
            .join(', ');
        } else {
          labelTarget.textContent = `${checked.length} ausgewählt`;
        }
      };

      ms.addEventListener('change', sync);
      sync();
    });
  };

  const initDropzones = (root = document) => {
    selectSelfAndAll(root, '.yf-dropzone').forEach((zone) => {
      if (zone.dataset.yfDropBound === 'true') return;
      zone.dataset.yfDropBound = 'true';

      const input = zone.querySelector('input[type="file"]');
      const filesOut = zone.querySelector('[data-yf-dropzone-files]');
      if (!input) return;

      const syncFiles = () => {
        if (!filesOut) return;
        const files = Array.from(input.files || []);
        if (!files.length) {
          filesOut.textContent = '';
        } else if (files.length === 1) {
          filesOut.textContent = files[0].name;
        } else {
          filesOut.textContent = `${files.length} Dateien gewählt`;
        }
      };

      input.addEventListener('change', syncFiles);
      ['dragenter', 'dragover'].forEach((evt) => {
        zone.addEventListener(evt, (event) => {
          event.preventDefault();
          zone.classList.add('is-dragover');
        });
      });
      ['dragleave', 'drop'].forEach((evt) => {
        zone.addEventListener(evt, (event) => {
          event.preventDefault();
          zone.classList.remove('is-dragover');
        });
      });
      zone.addEventListener('drop', (event) => {
        const dropped = event.dataTransfer?.files;
        if (!dropped?.length) return;
        try {
          const dt = new DataTransfer();
          Array.from(dropped).forEach((f) => dt.items.add(f));
          input.files = dt.files;
          input.dispatchEvent(new Event('change', { bubbles: true }));
        } catch {
          // Fallback wenn DataTransfer nicht unterstützt wird.
        }
      });
      syncFiles();
    });
  };

  const CP_PRESETS = [
    '#3b82f6', '#22c55e', '#d97706', '#e5484d',
    '#8b5cf6', '#14b8a6', '#c2a276', '#ff916b',
  ];

  const hexToRgb = (hex) => {
    const clean = String(hex || '').trim().replace(/^#/, '');
    if (/^[0-9a-f]{3}$/i.test(clean)) {
      return {
        r: parseInt(clean[0] + clean[0], 16),
        g: parseInt(clean[1] + clean[1], 16),
        b: parseInt(clean[2] + clean[2], 16),
      };
    }
    if (/^[0-9a-f]{6}$/i.test(clean)) {
      return {
        r: parseInt(clean.slice(0, 2), 16),
        g: parseInt(clean.slice(2, 4), 16),
        b: parseInt(clean.slice(4, 6), 16),
      };
    }
    return null;
  };

  const rgbToHex = (r, g, b) =>
    `#${[r, g, b].map((c) => Math.max(0, Math.min(255, Math.round(c))).toString(16).padStart(2, '0')).join('')}`;

  const rgbToHsv = (r, g, b) => {
    const rn = r / 255;
    const gn = g / 255;
    const bn = b / 255;
    const max = Math.max(rn, gn, bn);
    const min = Math.min(rn, gn, bn);
    const d = max - min;
    let h = 0;
    if (d !== 0) {
      if (max === rn) h = ((gn - bn) / d) % 6;
      else if (max === gn) h = (bn - rn) / d + 2;
      else h = (rn - gn) / d + 4;
      h = Math.round(h * 60);
      if (h < 0) h += 360;
    }
    return { h, s: max === 0 ? 0 : d / max, v: max };
  };

  const hsvToHex = (h, s, v) => {
    const c = v * s;
    const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = v - c;
    let r = 0; let g = 0; let b = 0;
    if (h < 60) { r = c; g = x; }
    else if (h < 120) { r = x; g = c; }
    else if (h < 180) { g = c; b = x; }
    else if (h < 240) { g = x; b = c; }
    else if (h < 300) { r = x; b = c; }
    else { r = c; b = x; }
    return rgbToHex((r + m) * 255, (g + m) * 255, (b + m) * 255);
  };

  const openColorPicker = (wrap, input) => {
    if (input.disabled || input.readOnly) return;
    if (activePicker && activePicker.input === input) {
      closeActivePicker();
      return;
    }
    closeActivePicker();

    const startRgb = hexToRgb(input.value) || { r: 59, g: 130, b: 246 };
    let hsv = rgbToHsv(startRgb.r, startRgb.g, startRgb.b);

    const el = document.createElement('div');
    el.className = 'yf-datepicker yf-colorpicker';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', 'Farbe auswählen');

    const position = () => {
      const rect = wrap.getBoundingClientRect();
      const pw = 264;
      const ph = el.offsetHeight || 310;
      const left = Math.min(Math.max(8, rect.left), window.innerWidth - pw - 8);
      const spaceBelow = window.innerHeight - rect.bottom - 8;
      const top =
        spaceBelow >= ph || spaceBelow >= rect.top
          ? Math.min(rect.bottom + 6, window.innerHeight - ph - 8)
          : Math.max(8, rect.top - ph - 6);
      el.style.left = `${left}px`;
      el.style.top = `${top}px`;
    };

    const sv = document.createElement('div');
    sv.className = 'yf-cp-sv';
    const thumb = document.createElement('span');
    thumb.className = 'yf-cp-thumb';
    sv.append(thumb);

    const hueInput = document.createElement('input');
    hueInput.type = 'range';
    hueInput.className = 'yf-cp-hue';
    hueInput.min = '0';
    hueInput.max = '359';
    hueInput.setAttribute('aria-label', 'Farbton');

    const row = document.createElement('div');
    row.className = 'yf-cp-row';

    const preview = document.createElement('span');
    preview.className = 'yf-cp-preview';

    const hexInput = document.createElement('input');
    hexInput.type = 'text';
    hexInput.className = 'yf-input is-sm yf-cp-hex';
    hexInput.maxLength = 7;
    hexInput.setAttribute('aria-label', 'Hex-Farbwert');

    row.append(preview, hexInput);

    if (typeof window.EyeDropper === 'function') {
      const eyeBtn = document.createElement('button');
      eyeBtn.type = 'button';
      eyeBtn.className = 'yf-icon-btn is-sm';
      eyeBtn.setAttribute('aria-label', 'Farbe vom Bildschirm aufnehmen');
      eyeBtn.innerHTML =
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<path d="m2 22 1-1h3l9-9"/><path d="M3 21v-3l9-9"/><path d="m15 6 3.4-3.4a2.1 2.1 0 1 1 3 3L18 9l.4.4a2.1 2.1 0 1 1-3 3l-3.8-3.8a2.1 2.1 0 1 1 3-3l.4.4Z"/></svg>';
      eyeBtn.addEventListener('click', async () => {
        try {
          const result = await new window.EyeDropper().open();
          const rgb = hexToRgb(result?.sRGBHex);
          if (rgb) {
            hsv = rgbToHsv(rgb.r, rgb.g, rgb.b);
            applyColor(true);
          }
        } catch {
          // Abgebrochen durch Nutzer.
        }
      });
      row.append(eyeBtn);
    }

    const presets = document.createElement('div');
    presets.className = 'yf-cp-presets';
    CP_PRESETS.forEach((hex) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'yf-cp-preset';
      btn.style.background = hex;
      btn.setAttribute('aria-label', `Farbe ${hex}`);
      btn.addEventListener('click', () => {
        const rgb = hexToRgb(hex);
        if (!rgb) return;
        hsv = rgbToHsv(rgb.r, rgb.g, rgb.b);
        applyColor(true);
      });
      presets.append(btn);
    });

    const foot = document.createElement('div');
    foot.className = 'yf-dp-foot';
    const doneBtn = document.createElement('button');
    doneBtn.type = 'button';
    doneBtn.className = 'yf-dp-action';
    doneBtn.textContent = 'Fertig';
    doneBtn.addEventListener('click', () => {
      closeActivePicker();
      input.focus();
    });
    foot.append(doneBtn);

    const applyColor = (emit) => {
      const hex = hsvToHex(hsv.h, hsv.s, hsv.v);
      sv.style.setProperty('--yf-cp-hue', String(hsv.h));
      hueInput.style.setProperty('--yf-cp-hue', String(hsv.h));
      hueInput.value = String(Math.round(hsv.h));
      thumb.style.left = `${hsv.s * 100}%`;
      thumb.style.top = `${(1 - hsv.v) * 100}%`;
      preview.style.background = hex;
      if (document.activeElement !== hexInput) hexInput.value = hex.toUpperCase();
      if (emit && input.value.toLowerCase() !== hex.toLowerCase()) {
        input.value = hex;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
      }
    };

    const updateSvFromPointer = (event) => {
      const rect = sv.getBoundingClientRect();
      hsv.s = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
      hsv.v = Math.max(0, Math.min(1, 1 - (event.clientY - rect.top) / rect.height));
      applyColor(true);
    };

    let draggingSv = false;
    sv.addEventListener('pointerdown', (event) => {
      draggingSv = true;
      sv.setPointerCapture?.(event.pointerId);
      updateSvFromPointer(event);
    });
    sv.addEventListener('pointermove', (event) => {
      if (draggingSv) updateSvFromPointer(event);
    });
    sv.addEventListener('pointerup', () => { draggingSv = false; });

    hueInput.addEventListener('input', () => {
      hsv.h = Number(hueInput.value);
      applyColor(true);
    });

    hexInput.addEventListener('input', () => {
      const rgb = hexToRgb(hexInput.value);
      if (!rgb) return;
      hsv = rgbToHsv(rgb.r, rgb.g, rgb.b);
      applyColor(true);
    });

    el.append(sv, hueInput, row, presets, foot);

    const onOutside = (event) => {
      if (el.contains(event.target) || wrap.contains(event.target)) return;
      closeActivePicker();
    };
    const onKeydown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeActivePicker();
        input.focus();
      }
    };

    pickerHost(wrap).append(el);
    wrap.setAttribute('aria-expanded', 'true');
    activePicker = { input, trigger: wrap, el, onOutside, onKeydown, reposition: position };
    applyColor(false);
    position();
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKeydown, true);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
  };

  const initColorInputs = (root = document) => {
    selectSelfAndAll(root, '.yf-color').forEach((wrap) => {
      if (wrap.dataset.yfColorBound === 'true') return;
      wrap.dataset.yfColorBound = 'true';
      const input = wrap.querySelector('input[type="color"]');
      const out = wrap.querySelector('.yf-color-value');
      if (!input) return;
      const sync = () => { if (out) out.textContent = input.value; };
      input.addEventListener('input', sync);
      input.addEventListener('change', sync);
      if (!input.hasAttribute('data-yf-native') && !wrap.hasAttribute('data-yf-native')) {
        input.addEventListener('click', (event) => {
          event.preventDefault();
          openColorPicker(wrap, input);
        });
        input.addEventListener('keydown', (event) => {
          if (event.key === 'Enter' || event.key === ' ' || (event.altKey && event.key === 'ArrowDown')) {
            event.preventDefault();
            openColorPicker(wrap, input);
          }
        });
      }
      sync();
    });
  };

  const initNativeDialogs = (root = document) => {
    selectSelfAndAll(root, 'dialog.yf-dialog').forEach((dlg) => {
      if (dlg.dataset.yfDialogBound === 'true') return;
      dlg.dataset.yfDialogBound = 'true';
      dlg.addEventListener('click', (event) => {
        if (event.target === dlg) dlg.close();
      });
      dlg.querySelectorAll('[data-yf-dialog-close]').forEach((btn) => {
        btn.addEventListener('click', () => dlg.close());
      });
    });

    selectSelfAndAll(root, '[data-yf-dialog-open]').forEach((trigger) => {
      if (trigger.dataset.yfDialogOpenBound === 'true') return;
      trigger.dataset.yfDialogOpenBound = 'true';
      trigger.addEventListener('click', () => {
        const dlg = document.getElementById(trigger.dataset.yfDialogOpen);
        if (dlg && typeof dlg.showModal === 'function' && !dlg.open) dlg.showModal();
      });
    });
  };

  document.addEventListener('pointerdown', (event) => {
    document.querySelectorAll('details.yf-popover[open], details.yf-multiselect[open]').forEach((el) => {
      if (!el.contains(event.target)) el.open = false;
    });
  });

  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    document.querySelectorAll('details.yf-popover[open], details.yf-multiselect[open]').forEach((el) => {
      el.open = false;
      el.querySelector('summary')?.focus();
    });
  });

  const initSelectWraps = (root = document) => {
    selectSelfAndAll(root, 'select.yf-select:not([multiple]):not([data-yf-native])').forEach((sel) => {
      if (sel.closest('.yf-select-wrap')) return;
      const wrap = document.createElement('span');
      wrap.className = 'yf-select-wrap';
      if (sel.classList.contains('is-auto')) wrap.classList.add('is-auto');
      sel.parentNode.insertBefore(wrap, sel);
      wrap.append(sel);
    });
  };

  const initComponents = (root = document) => {
    if (activePicker && !activePicker.input?.isConnected) closeActivePicker();
    initFloatingLabels(root);
    initAutoResize(root);
    initSelectWraps(root);
    initDateRangePickers(root);
    initDatePickers(root);
    initDateTimePickers(root);
    initTimePickers(root);
    initComboboxes(root);
    initMultiSelects(root);
    initDropzones(root);
    initColorInputs(root);
    initRanges(root);
    initSortableTables(root);
    initTableRowActions(root);
    initTableMobileBar(root);
    initTableFilters(root);
    initModals(root);
    initNativeDialogs(root);
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => initComponents());
  } else {
    initComponents();
  }

  window.YFComponents = {
    init: initComponents,
    openModal,
    closeModal,
    toast,
  };
})();
