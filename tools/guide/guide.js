const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const root = document.documentElement;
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

// 命令展开会改变首屏高度。过渡只发生在最后 96px，正文始终是纸白。
let boundary = 0;
function palette() {
  const remaining = boundary - scrollY;
  const day = remaining <= 1 ? 1 : reduced.matches ? 0 : Math.max(0, 1 - remaining / 96);
  if (Number(root.style.getPropertyValue('--daylight')) !== day) root.style.setProperty('--daylight', day);
}
new ResizeObserver(([entry]) => {
  boundary = entry.contentRect.height;
  palette();
}).observe(document.querySelector('.hero'));
window.addEventListener('scroll', palette, {passive: true});
reduced.addEventListener('change', palette);

function waves(canvas) {
  const gl = canvas.getContext('webgl2', {alpha: false, depth: false, antialias: false, powerPreference: 'low-power'});
  if (!gl) return;
  const vertex = `#version 300 es
    void main() {
      vec2 xy = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
      gl_Position = vec4(xy * 2. - 1., 0., 1.);
    }`;
  const program = gl.createProgram();
  const fragment = document.getElementById('gradient-waves').textContent;
  for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return;
  gl.useProgram(program);
  const uniform = name => gl.getUniformLocation(program, name);
  const time = uniform('time'), angle = uniform('lightAngle');
  gl.uniform1f(uniform('charcoal'), parseInt(getComputedStyle(root).getPropertyValue('--charcoal').trim().slice(1, 3), 16) / 255);
  const sun = 2 * Math.PI / 3;
  let phase = 1.8, light = sun, target = sun, last = 0, frame = 0, visible = false;
  function draw() {
    gl.uniform1f(time, phase);
    gl.uniform1f(angle, light);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  function tick(now) {
    frame = requestAnimationFrame(tick);
    if (now - last < 32) return;
    const delta = Math.min(.1, (now - last) / 1000);
    last = now;
    phase += .4 * delta;
    light += (target - light) * (1 - Math.exp(-delta / .6));
    draw();
  }
  function sync() {
    cancelAnimationFrame(frame);
    frame = visible && !document.hidden && !reduced.matches ? requestAnimationFrame(tick) : 0;
  }
  new ResizeObserver(([{contentRect: {width, height}}]) => {
    const budget = width < 740 ? 360000 : 720000;
    const scale = Math.min(devicePixelRatio, Math.sqrt(budget / (width * height)));
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.uniform2f(uniform('resolution'), canvas.width, canvas.height);
    draw();
  }).observe(canvas);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    sync();
  }, {rootMargin: '-54px 0px 0px'}).observe(canvas);
  reduced.addEventListener('change', sync);
  document.addEventListener('visibilitychange', sync);
  window.addEventListener('pointermove', event => {
    if (frame && event.pointerType === 'mouse') target = sun + (event.clientX / innerWidth - .5) * .6;
  }, {passive: true});
}
waves(document.querySelector('.waves'));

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
const rows = Array.from(document.querySelectorAll('.keys tr'), row => ({row, text: row.textContent.toLowerCase()}));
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

const chapters = Array.from(document.querySelectorAll('article > section'));
const observer = new IntersectionObserver(() => {
  const current = chapters.findIndex(section => section.getBoundingClientRect().bottom > 100);
  document.querySelectorAll('#chapters a').forEach((link, index) => {
    if (index === current && scrollY >= boundary - 48) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  });
}, {rootMargin: '-100px 0px 0px 0px'});
observer.observe(document.querySelector('.hero'));
for (const section of chapters) observer.observe(section);

// 「GS-2026」的二维码模块，静态样本不用在发布机安装编码器。
const qr = document.querySelector('.target canvas').getContext('2d');
qr.fillStyle = getComputedStyle(root).getPropertyValue('--carbon');
[0x1fda7f, 0x104e41, 0x175b5d, 0x174a5d, 0x17545d, 0x105041, 0x1fd57f, 0x1b00,
 0x46ff7, 0xc4220, 0x916f9, 0x18443a, 0x95447, 0x1caf00, 0xe97f, 0x13bd41,
 0x14ef5d, 0xac25d, 0x15175d, 0x1fc541, 0x15d77f].forEach((row, y) => {
  for (let x = 0; x < 21; x++) if (row & (1 << x)) qr.fillRect(x + 2, y + 2, 1, 1);
});

const duration = 10000;
const glide = 'cubic-bezier(.32,.02,.17,1)';
const out = 'cubic-bezier(.215,.61,.355,1)';
const pop = 'cubic-bezier(.24,1.21,.45,1)';
const move = (x, y) => `translate(${x}px,${y}px)`;

// 各轨共用时钟。只在布局变化或切换场景时读取坐标，不在逐帧回调里测量表格。
function timeline(scene) {
  const tracks = [];
  const get = selector => scene.querySelector(selector);
  const origin = get('.art').getBoundingClientRect();
  function point(selector, x = .5, y = .5) {
    const box = get(selector).getBoundingClientRect();
    return move(box.left - origin.left + box.width * x, box.top - origin.top + box.height * y);
  }
  function track(selector, property, keys) {
    const frames = keys.map(([ms, value, easing = 'linear']) => ({offset: ms / duration, [property]: value, easing}));
    frames.unshift({...frames[0], offset: 0});
    frames.push({...frames.at(-1), offset: 1});
    const nodes = typeof selector === 'string' ? scene.querySelectorAll(selector) : [selector];
    for (const el of nodes) {
      const animation = el.animate(frames, {duration, iterations: Infinity});
      animation.pause();
      tracks.push(animation);
    }
  }
  function show(selector, start, end = 9510) {
    track(selector, 'opacity', [[start, 0], [start + 210, 1], [end, 1], [end + 220, 0]]);
  }
  function lift(selector, start, end) {
    show(selector, start, end);
    track(selector, 'transform', [[start - 1, 'none'], [start, 'translateY(12px) scale(.982)', pop], [start + 480, 'none']]);
  }
  function cursor(keys) {
    show('.pointer', keys[0][0], keys.at(-1)[0]);
    track('.pointer', 'transform', keys.map(([ms, target, scale = 1]) => [ms, `${target} scale(${scale})`, glide]));
  }
  function stream(selector, start, interval) {
    for (const cell of scene.querySelectorAll(selector)) {
      track(cell, 'opacity', [[start, 0], [start + interval * 3, 1]]);
      start += interval;
    }
  }
  const cues = [...scene.querySelectorAll('.captions span')];
  cues.forEach((cue, i) => show(cue, Number(cue.dataset.at), Number(cues[i + 1]?.dataset.at ?? 9920) - 220));
  return {tracks, scene, mode: scene.dataset.mode, point, track, show, lift, cursor, stream};
}

function captureDemo({scene, mode, point, track, show, lift, cursor}) {
  if (mode === 'crop') {
    const edge = point('.target', .99, .63), qr = point('.decoded');
    cursor([[100, point('.surround', .2)], [1100, point('.target', .1, .27)], [1800, point('.target', .1, .27), .8],
      [2200, point('.target', .2, .4)], [3900, edge], [4210, edge, .75], [4330, edge], [4490, edge, .75],
      [4700, edge], [5700, edge], [7100, qr], [8600, qr]]);
    track('.target', 'filter', [[1260, 'blur(1.6px)'], [1800, 'none'], [9400, 'none'], [9920, 'blur(1.6px)']]);
    show('.marquee', 920);
    track('.marquee', 'inset', [[1050, '22% 35% 50% 0', glide], [1710, '-17px'], [2440, '-17px'],
      [2630, '-16px -17px -17px -17px'], [4450, '-16px -17px -17px -17px', out], [4860, '-6px']]);
    lift('.tools', 1820);
    lift('.decoded', 5860);
  } else if (mode === 'redact') {
    const tool = point('.checkerboard'), solid = point('.mosaic-solid');
    cursor([[100, point('.field')], [1180, point('.spot', .14)], [2450, tool], [2880, tool, .8],
      [3360, tool], [4370, solid], [4660, solid, .72], [5000, solid], [5720, solid]]);
    show('.spot b', 1100);
    track('.spot', 'boxShadow', [[530, 'none'], [980, '0 0 0 600px var(--dim)'], [2250, '0 0 0 600px var(--dim)'], [2720, 'none']]);
    lift('.choices', 2920);
    track('.private', 'backgroundColor', [[4660, 'transparent'], [5000, 'var(--carbon)'], [9440, 'var(--carbon)'], [9820, 'transparent']]);
  } else if (mode === 'roll') {
    track('.cash', 'transform', [[400, 'none', glide], [3390, 'translateY(-50%)'], [9300, 'translateY(-50%)', out], [9990, 'none']]);
    show('.counter', 3440, 6420);
    [...scene.querySelectorAll('.counter span')].forEach((el, i) => lift(el, 3460 + i * 1000, 4210 + i * 1000));
    show('.recording', 3470, 6680);
    lift('.formats', 6910);
  }
}

function desktopDemo({scene, mode, point, track, show, lift, cursor, stream}) {
  if (mode === 'pin') {
    const cells = [...scene.querySelectorAll('.cash tr:not(:first-child) td:nth-child(2)')];
    const sum = point('.sum', .8, .86);
    show('.drag-key', 760, 3100);
    cursor([[0, point('.cash', .18, .14)], [980, point('.cash', .44, .23)], [3020, point('.cash', .62, .76)],
      [4000, point('.cash', .62, .76)], [4780, sum], [4950, sum, .76], [5200, sum], [6500, sum], [7500, point('.cash', .6, .92)]]);
    track('.pinned', 'transform', [[0, 'translateY(24px) scale(.95)', pop], [800, 'none'], [9580, 'none'], [10000, 'translateY(24px) scale(.95)']]);
    cells.forEach((cell, i) => {
      const start = [970, 1750, 2420, 7310][i];
      track(cell, 'backgroundColor', [[start, 'transparent'], [start + 100, 'var(--selected)'], [9400, 'var(--selected)'], [9820, 'transparent']]);
    });
    lift('.partial', 1670, 2370);
    lift('.complete', 2570, 7090);
    lift('.copied', 5030, 6470);
    lift('.mixed', 7330);
  } else {
    const selected = mode === 'selection';
    if (selected) {
      const badge = point('.badge');
      cursor([[100, point('.english', .01, .1)], [1920, point('.english', .93, .9)], [2880, badge], [3100, badge, .76], [3380, badge]]);
      track('.english', 'backgroundSize', [[250, '0% 100%', glide], [1980, '100% 100%'], [9250, '100% 100%'], [9850, '0% 100%']]);
      lift('.badge', 2050, 3200);
    } else {
      const word = point('.ocr strong', .7, .93), translate = point('.ocr em:nth-child(2)');
      cursor([[1570, point('.english')], [2760, word], [4520, word], [5190, translate], [5340, translate, .76], [5760, translate]]);
      lift('.definition', 3110, 4610);
    }
    lift('.ocr', selected ? 3380 : 740);
    lift('.translation', selected ? 4800 : 5410);
    stream('.stream span', selected ? 4960 : 5590, 95);
  }
}

function workbenchDemo({mode, point, track, lift, cursor, stream}) {
  if (mode === 'scan') {
    const skew = 'rotate(-5deg)';
    track('.scan-sheet', 'transform', [[2440, skew, out], [3340, 'none'], [9250, 'none', glide], [10000, skew]]);
    track('.seal', 'opacity', [[4500, .74], [5750, 0], [9200, 0], [9840, .74]]);
    cursor([[2990, point('.clean .scan')], [4330, point('.clean .eraser')], [4580, point('.clean .eraser'), .72], [5100, point('.clean .eraser')]]);
  } else if (mode === 'review') {
    const cell = point('.results mark', .85, .88);
    cursor([[210, point('.results', .2, .25)], [1350, cell], [1560, cell, .8], [2100, cell], [3250, point('.sheet-pane .circle-check')]]);
    track('.original', 'transform', [[1510, 'translate(10%,12%) scale(.8)', out], [1690, 'none'], [9280, 'none', glide], [9950, 'translate(10%,12%) scale(.8)']]);
    track('.original', 'filter', [[1510, 'blur(1.2px)'], [1690, 'none'], [9420, 'none'], [9920, 'blur(1.2px)']]);
    track('.original tr:nth-child(5) td:last-child,.results tr:nth-child(6) td:last-child', 'boxShadow',
      [[1510, 'none'], [1690, 'inset 0 0 0 2px var(--excel)'], [9360, 'inset 0 0 0 2px var(--excel)'], [9820, 'none']]);
    track('.ledger mark,.review,.before', 'opacity', [[4410, 1], [4590, 0], [9370, 0], [9820, 1]]);
    lift('.after,.verified', 4660);
    lift('.next-page', 7250);
  } else {
    lift('.results tr:nth-child(n+7)', 1620);
    lift('.connected,.after', 2240);
    lift('.conflict', 3270, 4940);
    track('.page:nth-child(2) tr:first-child', 'opacity', [[920, 1], [1530, .16], [9200, .16], [9850, 1]]);
    stream('.translated tr:not(:first-child) td:not(:first-child)', 5110, 85);
  }
}

function excelDemo({scene, mode, point, track, show, lift, cursor}) {
  const notes = mode === 'notes';
  const source = scene.querySelectorAll('.raw td:last-child');
  const rows = scene.querySelectorAll('.exported tr:not(:first-child)');
  rows.forEach((row, i) => {
    const at = notes ? 250 + i * 220 : 490 + i * 2110;
    const from = source[i].getBoundingClientRect();
    const value = row.querySelector('span');
    const to = value.getBoundingClientRect();
    show(row, at);
    track(value, 'transform', [[at - 1, 'none'], [at, move(from.right - to.right, from.top - to.top), glide], [at + 720, 'none']]);
  });
  lift('.formula', 1240);
  const total = point('.exported tr:last-child td:last-child', .89, .85);
  const at = notes ? 2750 : 7350;
  cursor([[at - 840, point('.exported', .51, .28)], [at, total], [at + 950, total]]);
  lift('.comment', at + 280);
}

const demos = {capture: captureDemo, desktop: desktopDemo, workbench: workbenchDemo, excel: excelDemo};

function bindStage(stage) {
  const modes = [...stage.querySelectorAll('.modes button')];
  const scenes = [...stage.querySelectorAll('.sequence')];
  const control = stage.querySelector('.transport');
  let scene = scenes[0], visible = false, paused = reduced.matches, tracks = [];
  function sync() {
    control.setAttribute('aria-label', paused ? '播放' : '暂停');
    const play = visible && !paused && !document.hidden;
    for (const track of tracks) play ? track.play() : track.pause();
  }
  function reset(time) {
    for (const track of tracks) track.cancel();
    const animation = timeline(scene);
    demos[stage.closest('section').id](animation);
    tracks = animation.tracks;
    for (const track of tracks) track.currentTime = time;
    sync();
  }
  function begin() {
    paused = reduced.matches;
    reset(paused ? Number(scene.dataset.poster) : 0);
  }
  modes.forEach((button, index) => button.onclick = () => {
    scene = scenes[index];
    scenes.forEach((item, i) => {
      item.hidden = item !== scene;
      modes[i].setAttribute('aria-pressed', item === scene);
    });
    begin();
  });
  control.onclick = () => { paused = !paused; sync(); };
  stage.querySelector('.restart').onclick = () => { paused = false; reset(0); };
  new IntersectionObserver(([entry]) => {
    visible = entry.intersectionRatio >= .25;
    sync();
  }, {threshold: .25}).observe(stage);
  new ResizeObserver(() => {
    if (tracks.length) reset(tracks[0].currentTime % duration);
    else begin();
  }).observe(stage);
  document.addEventListener('visibilitychange', sync);
  reduced.addEventListener('change', begin);
}

for (const line of document.querySelectorAll('.stream')) {
  const chars = [...line.textContent];
  line.replaceChildren(...chars.map(char => {
    const run = document.createElement('span');
    run.textContent = char;
    return run;
  }));
}
for (const stage of document.querySelectorAll('.stage')) bindStage(stage);
