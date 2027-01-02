function setupNavDropdowns() {
  const groups = [...document.querySelectorAll('.nav-group')];
  if (!groups.length) return;
  const hoverCapable = matchMedia('(hover: hover) and (min-width: 961px)');
  const menu = document.querySelector('.menu-btn');
  let closeTimer = null;
  let hoverOpened = null;

  function setGroup(group, open) {
    group.classList.toggle('is-open', open);
    if (!open && hoverOpened === group) hoverOpened = null;
    const trigger = group.querySelector('.nav-trigger');
    const panel = group.querySelector('.nav-panel');
    if (trigger) trigger.setAttribute('aria-expanded', String(open));
    if (panel) panel.inert = !open;
  }

  function closeAll(except) {
    for (const g of groups) {
      if (g !== except) setGroup(g, false);
    }
  }

  for (const group of groups) {
    const trigger = group.querySelector('.nav-trigger');
    if (!trigger) continue;
    trigger.onclick = e => {
      e.stopPropagation();
      // 鼠标刚悬停展开面板后紧接着首次点击触发器时保持展开，不立刻反转收起。
      if (e.detail > 0 && group === hoverOpened && group.classList.contains('is-open')) {
        hoverOpened = null;
        return;
      }
      const willOpen = !group.classList.contains('is-open');
      hoverOpened = null;
      closeAll(group);
      setGroup(group, willOpen);
    };
    group.addEventListener('mouseenter', () => {
      if (!hoverCapable.matches) return;
      clearTimeout(closeTimer);
      const wasOpen = group.classList.contains('is-open');
      closeAll(group);
      setGroup(group, true);
      if (!wasOpen) hoverOpened = group;
    });
    group.addEventListener('mouseleave', () => {
      if (!hoverCapable.matches) return;
      clearTimeout(closeTimer);
      closeTimer = setTimeout(() => setGroup(group, false), 120);
    });
    // 键盘焦点离开当前分组时静默收起面板，避免遮挡后续焦点元素且绝不抢回焦点。
    group.addEventListener('focusout', e => {
      if (group.classList.contains('is-open') && !group.contains(e.relatedTarget)) {
        setGroup(group, false);
      }
    });
    group.addEventListener('click', e => {
      if (e.target.closest('.nav-panel a')) {
        closeAll();
        if (menu) menu.setAttribute('aria-expanded', 'false');
      }
    });
  }

  document.addEventListener('click', e => {
    if (!e.target.closest('.nav-group')) closeAll();
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    const opened = groups.find(g => g.classList.contains('is-open'));
    if (opened) {
      const returnFocus = opened.contains(document.activeElement);
      setGroup(opened, false);
      if (returnFocus) opened.querySelector('.nav-trigger')?.focus();
    }
  });
}

function setupManualNav() {
  const header = document.querySelector('.site-header');
  const groups = [...document.querySelectorAll('.nav-group')];
  const updateSpy = setupScrollSpy('.header-nav > a[href^="#"], #chapters a', 'start');
  setupHeaderMenu();
  setupNavDropdowns();

  function syncActiveGroup() {
    const activeChapter = document.querySelector('#chapters a[aria-current]');
    const id = activeChapter ? activeChapter.getAttribute('href').slice(1) : '';
    for (const group of groups) {
      const chapters = (group.dataset.chapters || '').split(' ');
      group.dataset.active = String(Boolean(id && chapters.includes(id)));
    }
  }

  function onScroll() {
    header.classList.toggle('is-scrolled', window.scrollY > 8);
    updateSpy();
    syncActiveGroup();
  }
  new ResizeObserver(onScroll).observe(document.body);
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll, { passive: true });
  onScroll();
}

function shortcuts() {
  const search = document.querySelector('.filters input');
  const buttons = document.querySelectorAll('.filters button');
  const sheet = document.querySelector('.keys');
  if (!search || !sheet) return;
  const rows = Array.from(sheet.querySelectorAll('tr'), row => ({ row, text: row.textContent.toLowerCase() }));
  function filter() {
    const scope = document.querySelector('.filters [aria-pressed=true]').value;
    const term = search.value.trim().toLowerCase();
    let count = 0;
    for (const { row, text } of rows) {
      row.hidden = (scope !== '' && row.dataset.scope !== scope) || !text.includes(term);
      if (!row.hidden) count++;
    }
    sheet.hidden = count === 0;
    document.getElementById('empty').hidden = count !== 0;
  }
  search.oninput = filter;
  for (const item of buttons) item.onclick = () => {
    for (const button of buttons) button.setAttribute('aria-pressed', button === item);
    filter();
  };
}

setupManualNav();
shortcuts();
initStages();
