// Read-only TypeScript Language Service. Project files are parsed, never executed.
const fs = require('fs');
const path = require('path');
const ts = require('./node_modules/typescript/lib/typescript.js');

try {
  const p = JSON.parse(fs.readFileSync(0, 'utf8'));
  const target = path.resolve(p.path), root = path.resolve(p.root);
  const ignored = new Set(['node_modules', '.git', '.venv', 'venv', '__pycache__', 'dist', 'build', '.next']);
  let options = {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler, jsx: ts.JsxEmit.ReactJSX,
    allowJs: true, checkJs: true, noEmit: true, strict: true};
  let config = null, files = [], errors = [];
  for (let dir = path.dirname(target); ; dir = path.dirname(dir)) {
    config = ['tsconfig.json', 'jsconfig.json'].map(name => path.join(dir, name)).find(fs.existsSync);
    if (config || dir === root || path.dirname(dir) === dir) break;
  }
  if (config) {
    const loaded = ts.readConfigFile(config, ts.sys.readFile);
    if (loaded.error) errors.push(loaded.error);
    else {
      const parsed = ts.parseJsonConfigFileContent(loaded.config, ts.sys, path.dirname(config));
      files = parsed.fileNames;
      options = {...options, ...parsed.options, noEmit: true};
      errors.push(...parsed.errors);
    }
  } else {
    function walk(dir) {
      for (const entry of fs.readdirSync(dir, {withFileTypes: true})) {
        if (files.length >= 3000) return;
        const full = path.join(dir, entry.name);
        if (entry.isDirectory() && !ignored.has(entry.name) && !entry.name.startsWith('_backup')) walk(full);
        else if (entry.isFile() && /\.[cm]?[jt]sx?$/.test(entry.name)) files.push(full);
      }
    }
    walk(root);
  }
  const truncated = files.length >= 3000;
  files = files.slice(0, 3000);
  if (!files.some(file => path.resolve(file).toLowerCase() === target.toLowerCase())) files.push(target);
  const host = {
    getScriptFileNames: () => files, getScriptVersion: () => '1',
    getScriptSnapshot: file => {
      const content = path.resolve(file).toLowerCase() === target.toLowerCase() ? p.code : ts.sys.readFile(file);
      return content === undefined ? undefined : ts.ScriptSnapshot.fromString(content);
    },
    getCurrentDirectory: () => root, getCompilationSettings: () => options,
    getDefaultLibFileName: opts => ts.getDefaultLibFilePath(opts),
    fileExists: ts.sys.fileExists, readFile: ts.sys.readFile, readDirectory: ts.sys.readDirectory,
    directoryExists: ts.sys.directoryExists, getDirectories: ts.sys.getDirectories,
    useCaseSensitiveFileNames: () => ts.sys.useCaseSensitiveFileNames,
    getNewLine: () => '\n',
  };
  const service = ts.createLanguageService(host);
  const program = service.getProgram();
  const source = program.getSourceFile(target);
  if (!source) throw new Error('Target is not part of the TypeScript program');
  const position = (file, offset) => {
    const src = program.getSourceFile(file) || ts.createSourceFile(file, ts.sys.readFile(file) || '', ts.ScriptTarget.Latest);
    const point = src.getLineAndCharacterOfPosition(offset);
    const start = src.getPositionOfLineAndCharacter(point.line, 0);
    return {path: file, line: point.line + 1, column: Array.from(src.text.slice(start, offset)).length + 1};
  };
  const diagnostic = d => ({...position(d.file ? d.file.fileName : target, d.start || 0),
    code: d.code, severity: d.category === ts.DiagnosticCategory.Error ? 'error' : 'warning',
    message: ts.flattenDiagnosticMessageText(d.messageText, '\n')});
  let items = [];
  if (p.action === 'diagnostics') {
    items = [...errors, ...service.getSyntacticDiagnostics(target), ...service.getSemanticDiagnostics(target)].map(diagnostic);
  } else if (p.action === 'symbols') {
    const visit = nodes => { for (const n of nodes || []) {
      items.push({name: n.text, kind: n.kind, ...position(target, n.spans[0].start)});
      visit(n.childItems);
    }};
    visit(service.getNavigationBarItems(target));
  } else {
    // The public API counts Unicode characters, TypeScript positions use UTF-16 units.
    const textLine = p.code.split(/\r?\n/)[p.line - 1] || '';
    const utf16Column = Array.from(textLine).slice(0, p.column - 1).join('').length;
    const offset = source.getPositionOfLineAndCharacter(p.line - 1, utf16Column);
    const found = p.action === 'definition' ? service.getDefinitionAtPosition(target, offset) : service.getReferencesAtPosition(target, offset);
    items = (found || []).map(n => ({name: n.name, kind: n.kind,
      ...position(n.fileName, n.textSpan.start), is_definition: n.isDefinition}));
  }
  process.stdout.write(JSON.stringify({items, config, project_files: files.length,
    project_files_truncated: truncated, limitations: 'Saved files only; missing dependencies and dynamic code can limit results.'}));
  service.dispose();
} catch (e) {
  process.stderr.write(String(e.stack || e));
  process.exitCode = 1;
}
