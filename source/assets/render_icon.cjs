// Electron-only SVG rasteriser for the app icon. Usage: electron render_icon.cjs <logo.svg> <out-dir>
// Writes icon-<size>.png with a real alpha channel; build_icon.py assembles the multi-size ICO.
const { app, BrowserWindow, dialog } = require('electron');
dialog.showErrorBox = () => {}; // never pop a native dialog in a build helper
for (const stream of [process.stdout, process.stderr]) stream.on('error', () => {});
process.on('uncaughtException', () => app.exit(1));
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

const scratch = path.join(os.tmpdir(), 'agentbox-icon-profile');
app.setPath('userData', scratch);
app.setPath('sessionData', scratch);
app.commandLine.appendSwitch('disable-gpu');

const svgFile = path.resolve(process.argv[2]);
const outDir = path.resolve(process.argv[3]);
const SIZES = [512, 256];

app.on('window-all-closed', () => {}); // keep running between sizes; app.quit() is explicit below
app.whenReady().then(async () => {
  const svg = await fs.readFile(svgFile, 'utf8');
  await fs.mkdir(outDir, { recursive: true });
  for (const size of SIZES) {
    const win = new BrowserWindow({ width: size, height: size, show: false, frame: false, transparent: true, useContentSize: true,
      webPreferences: { offscreen: true, sandbox: true } });
    const html = '<!doctype html><meta charset="utf-8"><style>html,body{margin:0;background:transparent;overflow:hidden}svg{display:block;width:' + size + 'px;height:' + size + 'px}</style>' + svg;
    await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
    await new Promise(resolve => setTimeout(resolve, 400));
    const image = await win.webContents.capturePage();
    await fs.writeFile(path.join(outDir, 'icon-' + size + '.png'), image.toPNG());
    win.destroy();
  }
  app.quit();
});
