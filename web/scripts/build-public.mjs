// `VITE_PUBLIC=1 vite build --outDir ../relay/dist --emptyOutDir`, also for Windows, where npm's shell doesn't know a variable in front.
import { build } from 'vite';

process.env.VITE_PUBLIC = '1';
await build({ build: { outDir: '../relay/dist', emptyOutDir: true } });
