const path = require('node:path');
// Keep extraction and atomic renames on the workspace volume, including redirected Windows caches.
process.env.ELECTRON_BUILDER_CACHE = path.resolve(__dirname, '../.build/tools');
const { build, Platform, Arch } = require('electron-builder');
build({ targets: Platform.WINDOWS.createTarget(['dir'], Arch.x64) })
  .catch(error => { console.error(error); process.exit(1); });
