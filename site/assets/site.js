// Two small extras. Every page is complete without them.

// Copy buttons
for (const box of document.querySelectorAll('.code')) {
  if (!navigator.clipboard) break;
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'copy';
  b.textContent = 'Copy';
  b.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(box.querySelector('pre').textContent.trim());
      b.textContent = 'Copied';
    } catch {
      b.textContent = 'Not copied';
    }
    setTimeout(() => { b.textContent = 'Copy'; }, 1600);
  });
  box.append(b);
}

// Replay of docs/assets/demo.cast with its recorded timing. data-t = seconds into the recording,
// data-s = which jobs hold or wait for cores from then on (a: build A, b: tests B, q: tests B queued).
const rec = document.querySelector('.rec');
if (rec) {
  const lines = [...rec.querySelectorAll('[data-t]')];
  const play = document.createElement('button');
  play.type = 'button';
  play.className = 'play';
  play.textContent = 'Play the recording (11 s)';
  document.querySelector('.playhere').append(play);
  let timers = [];
  play.addEventListener('click', () => {
    timers.forEach(clearTimeout);
    rec.className = 'rec';
    lines.forEach((l) => l.classList.add('later'));
    timers = lines.map((l) => setTimeout(() => {
      l.classList.remove('later');
      if (l.dataset.s !== undefined) rec.className = `rec ${l.dataset.s}`;
    }, l.dataset.t * 1000));
    timers.push(setTimeout(() => { play.textContent = 'Play it again'; }, 11200));
    play.textContent = 'Playing, click to restart';
  });
}
