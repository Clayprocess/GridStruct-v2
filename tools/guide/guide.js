const toc = document.querySelector('.toc button');
toc.hidden = false;
toc.addEventListener('click', () => {
  toc.setAttribute('aria-expanded', toc.getAttribute('aria-expanded') !== 'true');
});
const links = document.querySelectorAll('.toc a');
for (const link of links) {
  link.addEventListener('click', () => toc.setAttribute('aria-expanded', 'false'));
}

const copy = document.getElementById('copy-resume');
let timer;
copy.addEventListener('click', async () => {
  const code = document.getElementById('resume-cmd');
  let copied = false;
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
});

const search = document.querySelector('.filters input');
const filters = document.querySelectorAll('.filters button');
const rows = Array.from(document.querySelectorAll('.keys tr'), row => ({
  row, text: row.textContent.toLowerCase()
}));
function filter() {
  const scope = document.querySelector('.filters [aria-pressed=true]').value;
  const term = search.value.trim().toLowerCase();
  let count = 0;
  for (const {row, text} of rows) {
    row.hidden = (scope !== '' && row.dataset.scope !== scope) || !text.includes(term);
    if (!row.hidden) count++;
  }
  document.querySelector('.keys').hidden = count === 0;
  document.getElementById('empty').hidden = count !== 0;
}
search.addEventListener('input', filter);
for (const button of filters) {
  button.addEventListener('click', () => {
    for (const item of filters) item.setAttribute('aria-pressed', item === button);
    filter();
  });
}

// 筛选后下一章可能也在视口内；始终高亮顶栏下方正在读的第一章。
const chapters = Array.from(document.querySelectorAll('article > section'));
const observer = new IntersectionObserver(() => {
  const current = chapters.findIndex(section => section.getBoundingClientRect().bottom > 100);
  links.forEach((link, index) => {
    if (index === current) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  });
}, {rootMargin: '-100px 0px 0px'});
for (const section of chapters) observer.observe(section);
