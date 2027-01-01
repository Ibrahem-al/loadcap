// Draws the film from docs/assets/clip.json (python scripts/clip.py record): site/assets/clip-{light,dark}.{mp4,gif,png}
//
//     npm install --prefix FOLDER playwright-core @xterm/xterm      # once, in a folder outside the repository
//     node scripts/clip.mjs FOLDER [--from clip.json] [--to site/assets] [--at 3.5,12]      # --at: only these moments, as PNG
//
// CHROME names a Chromium (headless shell). ffmpeg (with libx264) and gifsicle must be in PATH. No window opens.
import {execFileSync, spawn} from 'node:child_process'
import {once} from 'node:events'
import {readFileSync, statSync} from 'node:fs'
import {createRequire} from 'node:module'
import {dirname, join, resolve} from 'node:path'
import {fileURLToPath, pathToFileURL} from 'node:url'

const here = dirname(fileURLToPath(import.meta.url)), root = dirname(here), [folder, ...rest] = process.argv.slice(2)
const option = (name, or) => rest.includes(name) ? rest[rest.indexOf(name) + 1] : or
const need = createRequire(join(resolve(folder), 'x.js')), {chromium} = need('playwright-core')
const film = JSON.parse(readFileSync(option('--from', join(root, 'docs/assets/clip.json')), 'utf8')), to = option('--to', join(root, 'site/assets'))
const FPS = 12, GIF_FPS = 6, STILL = 6
const browser = await chromium.launch({executablePath: process.env.CHROME, headless: true})
for (const theme of ['light', 'dark']) {
  const page = await browser.newPage({viewport: {width: 390, height: 560}, deviceScaleFactor: 2})
  await page.goto(pathToFileURL(join(here, 'clip.html')).href)
  await page.addStyleTag({path: need.resolve('@xterm/xterm/css/xterm.css')})
  await page.addScriptTag({path: need.resolve('@xterm/xterm/lib/xterm.js')})
  const long = await page.evaluate(([f, t]) => start(f, t), [film, theme])
  const picture = async (second, more) => {
    await page.evaluate(s => show(s), second)
    await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))     // (xterm.js draws in the next frame)
    return page.screenshot(more)
  }
  const name = join(to, 'clip-' + theme)
  if (option('--at')) {
    for (const s of option('--at').split(',')) await picture(+s, {path: name + '-' + s + '.png'})
    continue
  }
  const video = spawn('ffmpeg', ['-y', '-loglevel', 'error', '-threads', '2', '-f', 'image2pipe', '-c:v', 'png', '-r', FPS, '-i', '-', '-vf', 'scale=out_color_matrix=bt709:out_range=tv',
    '-c:v', 'libx264', '-threads', '2', '-preset', 'slow', '-crf', '20', '-pix_fmt', 'yuv420p', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-movflags', '+faststart', name + '.mp4'].map(String), {stdio: ['pipe', 'inherit', 'inherit']})
  for (let i = 0; i < long * FPS; i++) if (!video.stdin.write(await picture(i / FPS))) await once(video.stdin, 'drain')
  video.stdin.end()
  if ((await once(video, 'close'))[0]) throw new Error('ffmpeg failed')
  // the GIF: the same, fewer pictures and 64 colours
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', name + '.mp4', '-filter_complex', `[0]fps=${GIF_FPS},split[a][b];[a]palettegen=max_colors=64:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle`, name + '.gif'])
  execFileSync('gifsicle', ['-b', '-O3', '--lossy=20', name + '.gif'])
  await page.reload()
  await page.addStyleTag({path: need.resolve('@xterm/xterm/css/xterm.css')})
  await page.addScriptTag({path: need.resolve('@xterm/xterm/lib/xterm.js')})
  await page.evaluate(([f, t]) => start(f, t), [film, theme])
  // the still: 128 colours, half the size (the website shows it before the film has loaded)
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'image2pipe', '-c:v', 'png', '-i', '-', '-filter_complex', '[0]split[a][b];[a]palettegen=max_colors=128:reserve_transparent=0[p];[b][p]paletteuse=dither=none',
    '-frames:v', '1', '-pred', 'mixed', name + '.png'], {input: await picture(STILL)})
  console.log(theme, long.toFixed(1) + ' s', ...['mp4', 'gif', 'png'].map(e => e + ' ' + (statSync(name + '.' + e).size / 1e6).toFixed(2) + ' MB'))
}
await browser.close()
