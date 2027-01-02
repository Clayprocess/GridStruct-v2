const root = document.documentElement;
root.classList.add('js');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');

function setupHeaderMenu() {
  const menu = document.querySelector('.menu-btn');
  const nav = document.querySelector('.header-nav');
  if (!menu || !nav) return;
  menu.onclick = () => menu.setAttribute('aria-expanded', menu.getAttribute('aria-expanded') !== 'true');
  nav.onclick = e => { if (e.target.closest('a')) menu.setAttribute('aria-expanded', 'false'); };
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
      menu.setAttribute('aria-expanded', 'false');
      menu.focus();
    }
  });
}

function setupScrollSpy(linkSelector, fallbackId) {
  const links = [...document.querySelectorAll(linkSelector)];
  const seen = new Set();
  const targets = [];
  for (const link of links) {
    const href = link.getAttribute('href');
    if (!href || !href.startsWith('#') || seen.has(href)) continue;
    const node = document.querySelector(href);
    if (node) { seen.add(href); targets.push(node); }
  }
  // 顶栏省略部分章节时，按文档先后排序，防止末节高亮被前面的侧栏项覆盖。
  targets.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
  const fallback = fallbackId ? document.getElementById(fallbackId) : null;
  function update() {
    let active = null;
    for (const sec of targets) {
      if (sec.getBoundingClientRect().top <= window.innerHeight * 0.44) active = sec;
    }
    if (!active && fallback) active = fallback;
    for (const a of links) {
      if (active && a.getAttribute('href') === '#' + active.id) a.setAttribute('aria-current', 'location');
      else a.removeAttribute('aria-current');
    }
  }
  return update;
}
