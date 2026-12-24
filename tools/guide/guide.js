const root = document.documentElement;
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
root.classList.add('js');

function navigation() {
  const menu = document.querySelector('.menu');
  const header = document.querySelector('header');
  const links = [...document.querySelectorAll('#chapters a')];
  const chapters = links.map(link => document.querySelector(link.hash));
  const workbench = document.getElementById('workbench');
  menu.hidden = false;
  menu.onclick = () => menu.setAttribute('aria-expanded', menu.getAttribute('aria-expanded') !== 'true');
  header.onclick = event => {
    if (event.target.closest('a')) menu.setAttribute('aria-expanded', 'false');
  };
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
      menu.setAttribute('aria-expanded', 'false');
      menu.focus();
    }
  });

  // 沿幕间留白变色，标题与正文只在明度交界处反转，避免灰底灰字。
  let current = -1, last;
  function palette() {
    const edge = workbench.getBoundingClientRect().top / innerHeight;
    const t = reduced.matches ? Number(edge < .53) : Math.max(0, Math.min(1, (.74 - edge) / .42));
    const light = t * t * (3 - 2 * t);
    const index = chapters.findLastIndex((section, i) => section.getBoundingClientRect().top < innerHeight * .33
      && getComputedStyle(links[i]).display !== 'none');
    if (last !== light) {
      root.style.setProperty('--daylight', `${light * 100}%`);
      root.classList.toggle('day', light >= .44);
      last = light;
    }
    if (index === current) return;
    links[current]?.removeAttribute('aria-current');
    links[index]?.setAttribute('aria-current', 'location');
    current = index;
  }
  new ResizeObserver(palette).observe(document.body);
  window.addEventListener('scroll', palette, {passive: true});
  window.addEventListener('resize', palette);
  reduced.addEventListener('change', palette);
  palette();
}

function download() {
  const copy = document.getElementById('copy-resume');
  const code = document.getElementById('resume-cmd');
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

function shortcuts() {
  const search = document.querySelector('.filters input');
  const buttons = document.querySelectorAll('.filters button');
  const sheet = document.querySelector('.keys');
  const rows = Array.from(sheet.querySelectorAll('tr'), row => ({row, text: row.textContent.toLowerCase()}));
  function filter() {
    const scope = document.querySelector('.filters [aria-pressed=true]').value;
    const term = search.value.trim().toLowerCase();
    let count = 0;
    for (const {row, text} of rows) {
      row.hidden = (scope !== '' && row.dataset.scope !== scope) || !text.includes(term);
      if (!row.hidden) count++;
    }
    sheet.scrollTop = 0;
    sheet.hidden = count === 0;
    document.getElementById('empty').hidden = count !== 0;
  }
  search.oninput = filter;
  for (const button of buttons) button.onclick = () => {
    for (const item of buttons) item.setAttribute('aria-pressed', item === button);
    filter();
  };
}

function samples() {
  // 「GS-2026」的二维码模块，静态样本不用在发布机安装编码器。
  const qr = document.querySelector('.target canvas').getContext('2d');
  qr.fillStyle = getComputedStyle(root).getPropertyValue('--carbon');
  [0x1fda7f, 0x104e41, 0x175b5d, 0x174a5d, 0x17545d, 0x105041, 0x1fd57f, 0x1b00,
   0x46ff7, 0xc4220, 0x916f9, 0x18443a, 0x95447, 0x1caf00, 0xe97f, 0x13bd41,
   0x14ef5d, 0xac25d, 0x15175d, 0x1fc541, 0x15d77f].forEach((row, y) => {
    for (let x = 0; x < 21; x++) if (row & (1 << x)) qr.fillRect(x + 2, y + 2, 1, 1);
  });
  for (const line of document.querySelectorAll('.stream')) {
    line.replaceChildren(...[...line.textContent].map(char => {
      const run = document.createElement('span');
      run.textContent = char;
      return run;
    }));
  }
}

const glide = 'cubic-bezier(.32,.02,.17,1)';
const out = 'cubic-bezier(.215,.61,.355,1)';
const pop = 'cubic-bezier(.24,1.21,.45,1)';
const move = (x, y) => `translate(${x}px,${y}px)`;

// 分镜按万分比编排；倒计时、查词等待和原图联动需要在提速后保持产品的真实时长。
const cycle = 10000;
function timeline(scene, ring, duration, demo) {
  const real = ms => ms * cycle / duration;
  const tracks = [];
  const origin = scene.querySelector('.art').getBoundingClientRect();
  function point(selector, x = .5, y = .5) {
    const box = scene.querySelector(selector).getBoundingClientRect();
    return move(box.left - origin.left + box.width * x, box.top - origin.top + box.height * y);
  }
  function track(target, property, keys) {
    const frames = keys.map(([at, value, easing = 'linear']) => ({offset: at / cycle, [property]: value, easing}));
    frames.unshift({...frames[0], offset: 0});
    frames.push({...frames.at(-1), offset: 1});
    const nodes = typeof target === 'string' ? scene.querySelectorAll(target) : [target];
    for (const node of nodes) tracks.push([node, frames]);
  }
  function show(target, start, end = 9510) {
    track(target, 'opacity', [[start, 0], [start + 210, 1], [end, 1], [end + 220, 0]]);
  }
  function lift(target, start, end) {
    show(target, start, end);
    track(target, 'transform', [[start, 'translateY(12px) scale(.982)', pop], [start + 480, 'none']]);
  }
  function cursor(keys) {
    show('.pointer', keys[0][0], keys.at(-1)[0]);
    track('.pointer', 'transform', keys.map(([at, target, scale = 1]) => [at, `${target} scale(${scale})`, glide]));
  }
  function stream(selector, start, interval) {
    for (const cell of scene.querySelectorAll(selector)) {
      track(cell, 'opacity', [[start, 0], [start + interval * 3, 1]]);
      start += interval;
    }
  }
  track(ring, 'strokeDashoffset', [[0, 100], [cycle, 0]]);
  track('.art', 'opacity', [[0, 0], [380, 1], [9580, 1], [cycle, 0]]);
  const cues = [...scene.querySelectorAll('.captions span')];
  cues.forEach((cue, i) => show(cue, Number(cue.dataset.at), Number(cues[i + 1]?.dataset.at ?? 9920) - 220));
  // 先读完静态布局，避免首帧变换污染后续落点。
  demo({scene, mode: scene.dataset.mode, real, point, track, show, lift, cursor, stream});
  return tracks.map(([el, frames]) => el.animate(frames, {duration, fill: 'both'}));
}

function captureDemo({scene, mode, real, point, track, show, lift, cursor}) {
  if (mode === 'crop') {
    const edge = point('.target', 1.02, .63), qr = point('.decoded', .8, .8);
    cursor([[100, point('.surround', .2)], [1100, point('.target', .1, .27)], [1800, point('.target', .1, .27), .8],
      [2200, point('.target', .2, .4)], [3900, edge], [4210, edge, .75], [4330, edge], [4490, edge, .75],
      [4700, edge], [5700, edge], [7100, qr], [8600, qr]]);
    track('.target', 'filter', [[1260, 'blur(1.6px)'], [1800, 'none']]);
    show('.marquee', 920);
    track('.marquee', 'inset', [[1050, '22% 35% 50% 0', glide], [1710, '-14px'], [2440, '-14px'],
      [2630, '-13px -14px -14px -14px'], [4450, '-13px -14px -14px -14px', out], [4860, '-6px']]);
    lift('.tools', 1820);
    lift('.decoded', 5860);
  } else if (mode === 'redact') {
    const tool = point('.checkerboard'), solid = point('.mosaic-solid');
    cursor([[100, point('.field')], [1180, point('.spot', .14)], [2450, tool], [2880, tool, .8],
      [3360, tool], [3890, point('.blur')], [4720, point('.mosaic-pixel')], [5470, solid], [5680, solid, .72], [6090, solid]]);
    show('.spot b', 1100);
    track('.spot', 'boxShadow', [[530, 'none'], [980, '0 0 0 600px var(--dim)'], [2250, '0 0 0 600px var(--dim)'], [2720, 'none']]);
    lift('.choices', 2920);
    track('.private', 'filter', [[3790, 'none'], [4000, 'blur(4px)'], [4590, 'blur(4px)'], [4730, 'none']]);
    show('.private i', 4530, 5550);
    track('.private', 'backgroundColor', [[5460, 'transparent'], [5740, 'var(--carbon)']]);
  } else {
    const start = 6700 - real(3000);
    track('.cash', 'transform', [[230, 'none', glide], [start, 'translateY(-50%)']]);
    show('.counter,.recording', start, 6700);
    scene.querySelectorAll('.counter span').forEach((el, i) => {
      const at = start + i * real(1000);
      lift(el, at, at + real(750));
    });
    lift('.formats', 6910);
  }
}

function pinDemo({scene, point, track, show, lift, cursor}) {
  const cells = scene.querySelectorAll('.cash tr:not(:first-child) td:nth-child(2)');
  const sum = point('.sum', .8, .86);
  show('.drag-key', 760, 3100);
  cursor([[0, point('.cash', .18, .14)], [980, point('.cash', .44, .23)], [3020, point('.cash', .62, .76)],
    [4000, point('.cash', .62, .76)], [4780, sum], [4950, sum, .76], [5200, sum], [5900, sum], [6770, point('.cash', .6, .92)]]);
  track('.pinned', 'transform', [[0, 'translateY(24px) scale(.95)', pop], [800, 'none'], [8170, 'none', glide], [8830, 'scale(.38)']]);
  cells.forEach((cell, i) => {
    const start = [970, 1750, 2420, 6500][i];
    track(cell, 'backgroundColor', [[start, 'transparent'], [start + 100, 'var(--selected)'], [8000, 'var(--selected)'], [8270, 'transparent']]);
  });
  lift('.partial', 1670, 2370);
  lift('.complete', 2570, 6270);
  lift('.copied', 5030, 5970);
  lift('.mixed', 6530, 7960);
  lift('.thumbnail', 8710);
}

function wordsDemo({mode, real, point, track, lift, cursor, stream}) {
  const selected = mode === 'selection';
  if (selected) {
    const badge = point('.badge');
    cursor([[100, point('.english', .01, .1)], [1920, point('.english', .93, .9)], [2880, badge], [3100, badge, .76], [3380, badge]]);
    track('.english', 'backgroundSize', [[250, '0% 100%', glide], [1980, '100% 100%']]);
    lift('.badge', 2050, 3200);
  } else {
    const word = point('.ocr strong', .7, .93), translate = point('.ocr em:nth-child(2)');
    cursor([[1570, point('.english')], [2760, word], [4520, word], [5190, translate], [5340, translate, .76], [5760, translate]]);
    lift('.definition', 2760 + real(350), 4610);
  }
  lift('.ocr', selected ? 3380 : 740);
  lift('.translation', selected ? 4800 : 5410);
  stream('.stream span', selected ? 4960 : 5590, 95);
}

function workbenchDemo({mode, real, point, track, lift, cursor, stream}) {
  if (mode === 'scan') {
    track('.scan-sheet', 'transform', [[2440, 'rotate(-5deg)', out], [3340, 'none']]);
    track('.seal', 'opacity', [[4500, .74], [5750, 0]]);
    cursor([[2990, point('.clean .scan')], [4330, point('.clean .eraser')], [4580, point('.clean .eraser'), .72], [5100, point('.clean .eraser')]]);
  } else if (mode === 'review') {
    const cell = point('.results mark', .85, .88);
    cursor([[210, point('.results', .2, .25)], [1350, cell], [1560, cell, .8], [2100, cell],
      [2580, point('.results mark', .15, .92)], [3970, point('.results mark', .15, .92)], [4580, point('.sheet-pane .circle-check')]]);
    const focus = 1510 + real(180);
    track('.original', 'transform', [[1510, 'translate(3%,4%) scale(.9)', out], [focus, 'none']]);
    track('.original', 'filter', [[1510, 'blur(1.2px)'], [focus, 'none']]);
    track('.original tr:nth-child(5) td:last-child,.results tr:nth-child(6) td:last-child', 'boxShadow',
      [[1510, 'none'], [focus, 'inset 0 0 0 2px var(--excel)']]);
    track('.ledger mark,.review,.before', 'opacity', [[4410, 1], [4590, 0]]);
    lift('.after,.verified', 4660);
    lift('.next-page', 7250);
  } else {
    lift('.results tr:nth-child(n+7)', 1620);
    lift('.connected,.after', 2240);
    lift('.conflict', 3270, 4940);
    track('.page:nth-child(2) tr:first-child', 'opacity', [[920, 1], [1530, .16]]);
    stream('.translated tr:not(:first-child) td:not(:first-child)', 5110, 85);
  }
}

function gridDemo({point, track, show, lift, cursor}) {
  const line = point('.region', .666, .57);
  cursor([[230, point('.region', 0, 0)], [1540, point('.region', 1, 1)], [2210, point('.region', .58, .4)],
    [3120, line], [4020, line], [5120, line], [6200, point('.region', .05, .06)], [6950, point('.region', .56, .12)]]);
  track('.draft .marquee', 'inset', [[230, '0 100% 100% 0', glide], [1540, '0 0% 0% 0']]);
  show('.horizontal', 2190, 3410);
  show('.vertical', 3030, 6240);
  track('.vertical', 'transform', [[4730, 'none'], [4910, 'translateX(1px)']]);
  lift('.vertical span', 4820, 6110);
  show('.merge', 6740, 8300);
}

function freezeDemo({point, track, show, lift, cursor}) {
  cursor([[120, point('.region', .08, .2)], [1380, point('.region', .08, .4)], [1980, point('.region', .08, .2)],
    [2830, point('.region', .32, .2)], [3530, point('.frozen em')], [4710, point('.preview em')], [5100, point('.preview em'), .8],
    [6160, point('.pages em')], [6800, point('.pages em'), .8], [7170, point('.pages em')],
    [8200, point('.partial-export em')], [8430, point('.partial-export em'), .8], [8540, point('.partial-export em')]]);
  track('.freeze-x', 'top', [[120, '20%', glide], [1380, '40%']]);
  track('.freeze-y', 'left', [[1980, '8%', glide], [2830, '32%']]);
  lift('.preview', 3650, 5080);
  show('.exported .decimal', 5160);
  show('.pages span', 5490);
  lift('.partial-export', 7270, 8560);
  lift('.saved', 8680);
}

function excelDemo({scene, mode, point, track, lift, cursor}) {
  const from = scene.querySelector('.field span').getBoundingClientRect();
  const value = scene.querySelector('.exported span');
  const to = value.getBoundingClientRect();
  track(value, 'translate', [[1830, `${from.right - to.right}px ${from.top - to.top}px`, glide], [2860, 'none']]);
  track(value, 'opacity', [[1830, 0], [2190, 1]]);
  track('.field span', 'opacity', [[1850, 1], [2190, .32], [2900, .32], [3450, 1]]);
  lift('.book .bar > span,.exported tr:nth-child(3) td:last-child', 3040);
  lift('.formula', 4540);
  if (mode === 'notes') {
    const total = point('.exported tr:last-child td:last-child', .89, .85);
    cursor([[4700, point('.exported', .51, .28)], [5650, total], [6820, total]]);
    lift('.comment', 5840);
  }
}

function memoryDemo({track, show, lift}) {
  track('.chip', 'transform', [[0, 'scale(.78)', out], [1500, 'none'], [5700, 'none', glide], [7460, 'scale(.85)']]);
  track('.boundary', 'opacity', [[200, .35, out], [2500, 1], [5840, 1, glide], [7540, .7]]);
  track('.usage i', 'transform', [[420, 'scaleX(.1)', out], [2280, 'scaleX(1)'], [5870, 'scaleX(1)', glide], [7510, 'scaleX(0)']]);
  show('.idle', 0, 6630);
  lift('.elapsed', 4620);
  lift('.release', 6980);
}

function updateDemo({scene, track, lift}) {
  scene.querySelectorAll('.layer').forEach((row, i) => lift(row, 120 + i * 280));
  track('.layer:first-child', 'translate', [[1400, 'none', out], [2040, '0 -5px'], [5280, '0 -5px', glide], [6110, 'none']]);
  track('.progress', 'transform', [[1900, 'scaleX(0)', glide], [4850, 'scaleX(1)']]);
  lift('.layer .check', 4870);
  lift('.verified', 5520);
}

const demos = {
  capture: captureDemo, pin: pinDemo, words: wordsDemo, workbench: workbenchDemo,
  grid: gridDemo, freeze: freezeDemo, excel: excelDemo, memory: memoryDemo, update: updateDemo,
};

function bindStage(stage) {
  const modes = [...stage.querySelectorAll('.modes button')];
  const scenes = [...stage.querySelectorAll('.sequence')];
  const cinema = stage.querySelector('.cinema');
  const control = stage.querySelector('.transport');
  const ring = control.querySelector('circle');
  const duration = parseFloat(getComputedStyle(cinema).getPropertyValue('--period')) * 1000;
  let index = 0, visible = false, paused = reduced.matches, tracks = [];
  function sync() {
    control.setAttribute('aria-label', paused ? '播放' : '暂停');
    const play = visible && !paused && !document.hidden;
    for (const track of tracks) play ? track.play() : track.pause();
  }
  function start(time) {
    for (const track of tracks) track.cancel();
    tracks = timeline(scenes[index], ring, duration, demos[stage.dataset.stage]);
    for (const track of tracks) track.currentTime = time;
    // 以圆环结束为准，不另开定时器，离屏或切标签页时不会偷跑步进。
    tracks[0].onfinish = () => select((index + 1) % scenes.length);
    sync();
  }
  function select(next) {
    index = next;
    scenes.forEach((scene, i) => { scene.hidden = i !== index; });
    modes.forEach((button, i) => button.setAttribute('aria-pressed', i === index));
    start(paused ? duration * Number(scenes[index].dataset.poster) / cycle : 0);
  }
  modes.forEach((button, i) => { button.onclick = () => select(i); });
  control.onclick = () => { paused = !paused; sync(); };
  stage.querySelector('.restart').onclick = () => { paused = false; start(0); };
  new IntersectionObserver(([entry]) => {
    visible = entry.intersectionRatio >= .2;
    sync();
  }, {threshold: .2}).observe(cinema);
  new ResizeObserver(() => {
    if (tracks.length) start(tracks[0].currentTime);
    else select(0);
  }).observe(cinema);
  document.addEventListener('visibilitychange', sync);
  reduced.addEventListener('change', () => { paused = reduced.matches; select(index); });
}

navigation();
download();
shortcuts();
samples();
for (const stage of document.querySelectorAll('.stage')) bindStage(stage);
new IntersectionObserver(([entry]) => {
  entry.target.classList.toggle('away', !entry.isIntersecting);
}).observe(document.querySelector('.aperture'));
