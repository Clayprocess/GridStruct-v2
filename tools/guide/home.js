function setupThemeAndHeader() {
  const shell = document.getElementById('page-shell');
  const header = document.querySelector('.site-header');
  const lightBand = document.getElementById('showroom');
  const updateSpy = setupScrollSpy('.header-nav a[href^="#"]');
  setupHeaderMenu();

  let currentTheme = 'dark';
  const HYSTERESIS = 24;

  function applyTheme(next) {
    if (next === currentTheme) return;
    currentTheme = next;
    shell.dataset.theme = next;
    document.body.dataset.theme = next;
  }

  function onScroll() {
    header.classList.toggle('is-scrolled', window.scrollY > 32);
    if (lightBand) {
      const r = lightBand.getBoundingClientRect();
      const anchor = window.innerHeight * 0.42;
      if (currentTheme === 'dark') {
        if (r.top <= anchor - HYSTERESIS && r.bottom > anchor + HYSTERESIS) applyTheme('light');
      } else {
        if (r.top > anchor + HYSTERESIS || r.bottom <= anchor - HYSTERESIS) applyTheme('dark');
      }
    }
    updateSpy();
  }

  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll, { passive: true });
  onScroll();
}

function setupReveals() {
  const nodes = [...document.querySelectorAll('.reveal')];
  if (reduced.matches) {
    nodes.forEach(n => n.classList.add('is-in'));
    return;
  }
  const io = new IntersectionObserver(entries => {
    for (const e of entries) {
      if (e.isIntersecting) {
        e.target.classList.add('is-in');
        io.unobserve(e.target);
      }
    }
  }, { threshold: 0.06, rootMargin: '0px 0px -28px 0px' });
  nodes.forEach(n => io.observe(n));
}

setupThemeAndHeader();
setupReveals();
initStages();
