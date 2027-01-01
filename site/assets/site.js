// Small extras: every page is complete without them.
const [COPY, COPIED, FAILED] = {
  'zh-Hans': ['复制', '已复制', '复制失败'],
  ja: ['コピー', 'コピー済み', '失敗'],
  ko: ['복사', '복사됨', '복사 실패'],
  es: ['Copiar', 'Copiado', 'Falló'],
  'pt-BR': ['Copiar', 'Copiado', 'Falhou'],
  de: ['Kopieren', 'Kopiert', 'Fehler'],
  fr: ['Copier', 'Copié', 'Échec'],
}[document.documentElement.lang] || ['Copy', 'Copied', 'Not copied'];

// Copy buttons
for (const box of document.querySelectorAll('.code')) {
  if (!navigator.clipboard) break;
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'copy';
  b.textContent = COPY;
  b.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(box.querySelector('pre').textContent.trim());
      b.textContent = COPIED;
    } catch {
      b.textContent = FAILED;
    }
    setTimeout(() => { b.textContent = COPY; }, 1600);
  });
  box.append(b);
}

// The film on the landing page is a still until the page has loaded and it comes into view.
// It starts by itself only if motion is welcome and data isn't scarce; the controls are there either way.
const still = document.getElementById('film');
if (still && 'IntersectionObserver' in window) {
  const seen = new IntersectionObserver((entries) => {
    if (!entries.some((e) => e.isIntersecting)) return;
    seen.disconnect();
    const calm = matchMedia('(prefers-reduced-motion: reduce)').matches || navigator.connection?.saveData;
    const film = document.createElement('video');
    for (const name of ['class', 'width', 'height']) film.setAttribute(name, still.getAttribute(name));
    film.setAttribute('aria-label', still.alt);
    film.muted = film.loop = film.playsInline = film.controls = true;
    film.preload = calm ? 'none' : 'auto';
    film.autoplay = !calm;
    film.poster = still.currentSrc;
    film.src = still.currentSrc.replace('.png', '.mp4');
    still.parentElement.replaceWith(film);
  });
  addEventListener('load', () => seen.observe(still));
}
