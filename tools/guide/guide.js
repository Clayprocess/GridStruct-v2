function setupNavDropdowns() {
  const groups = [...document.querySelectorAll('.nav-group')];
  if (!groups.length) return;
  const hoverCapable = matchMedia('(hover: hover) and (min-width: 961px)');
  const menu = document.querySelector('.menu-btn');
  let closeTimer = null;

  function setGroup(group, open) {
    group.classList.toggle('is-open', open);
    const trigger = group.querySelector('.nav-trigger');
    if (trigger) trigger.setAttribute('aria-expanded', String(open));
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
      const willOpen = !group.classList.contains('is-open');
      closeAll(group);
      setGroup(group, willOpen);
    };
    group.addEventListener('mouseenter', () => {
      if (!hoverCapable.matches) return;
      clearTimeout(closeTimer);
      closeAll(group);
      setGroup(group, true);
    });
    group.addEventListener('mouseleave', () => {
      if (!hoverCapable.matches) return;
      clearTimeout(closeTimer);
      closeTimer = setTimeout(() => setGroup(group, false), 120);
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
      setGroup(opened, false);
      opened.querySelector('.nav-trigger')?.focus();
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
