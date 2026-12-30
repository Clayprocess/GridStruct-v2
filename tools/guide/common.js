const root = document.documentElement;
root.classList.add('js');

function navigation() {
  const menu = document.querySelector('.menu');
  menu.hidden = false;
  menu.onclick = () => menu.setAttribute('aria-expanded', menu.getAttribute('aria-expanded') !== 'true');
  document.querySelector('header').onclick = event => {
    if (event.target.closest('a')) menu.setAttribute('aria-expanded', 'false');
  };
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
      menu.setAttribute('aria-expanded', 'false');
      menu.focus();
    }
  });

  // 同一节可以同时出现在顶栏和侧栏；跨页链接不参与当前页定位。
  const links = [...document.querySelectorAll('header nav a[href^="#"], #chapters a')];
  const chapters = [...document.querySelectorAll('article > section')].filter(section =>
    links.some(link => link.hash === '#' + section.id));
  const first = document.getElementById('start');
  let current;
  function highlight() {
    const section = chapters.findLast(item => item.getBoundingClientRect().top < innerHeight * .3) ?? first;
    if (section === current) return;
    current = section;
    for (const link of links) {
      if (section && link.hash === '#' + section.id) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    }
  }
  new ResizeObserver(highlight).observe(document.body);
  window.addEventListener('scroll', highlight, {passive: true});
  window.addEventListener('resize', highlight);
  highlight();
}

function download() {
  const copy = document.getElementById('copy-command');
  const code = document.getElementById('download-cmd');
  let timer;
  copy.onclick = async () => {
    let copied;
    try {
      await navigator.clipboard.writeText(code.textContent);
      copied = true;
    } catch {
      // 本地文件或公司策略可能禁止剪贴板 API；失败时留下选区供手动复制。
      const selection = window.getSelection();
      selection.selectAllChildren(code);
      copied = document.execCommand('copy');
      if (copied) selection.removeAllRanges();
    }
    copy.textContent = copied ? '已复制' : '请按 Ctrl+C';
    clearTimeout(timer);
    timer = setTimeout(() => { copy.textContent = '复制命令'; }, 1800);
  };
}

navigation();
download();
