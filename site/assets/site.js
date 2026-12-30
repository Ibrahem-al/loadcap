// Copy buttons: a small extra, every page is complete without them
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
