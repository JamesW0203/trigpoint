// Trigpoint's TypeScript/JavaScript analyser, run as a child process:
//
//   node worker.mjs <directory of the pinned typescript package>
//
// One JSON request per stdin line, one JSON response per stdout line:
//   {"id":1,"method":"open","params":{"root","files","tsconfigs","workspaces"}} -> {"projects": n}
//   {"id":2,"method":"scan","params":{}}             -> {"files": {path: {symbols, imports, lines, error}}}
//   {"id":3,"method":"calls","params":{"files":[...]}} -> {"files": {path: {sites, inherits, error}}}
// Paths in requests and responses are relative to the repository root and use "/".
//
// "scan" (layer 2) only parses syntax. "calls" (layer 3) type-checks one tsconfig
// project at a time and asks the checker where each call goes. Both name a
// declaration with the same qualified name (qualOf), so call targets line up
// with the symbols the scan reported.

import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";

const ts = createRequire(import.meta.url)(process.argv[2]);

const SOURCE_EXTENSIONS = [".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"];
const MAX_CACHED_PROGRAMS = 4;

const DEFAULT_OPTIONS = {
  target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.CommonJS,
  moduleResolution: ts.ModuleResolutionKind.Node10 ?? ts.ModuleResolutionKind.NodeJs,
  jsx: ts.JsxEmit.Preserve,
  esModuleInterop: true,
  allowSyntheticDefaultImports: true,
  resolveJsonModule: true,
};

let repo = null;

// ---------------------------------------------------------------------------
// paths
// ---------------------------------------------------------------------------

const toAbs = (rel) => (rel === "." ? repo.root : path.join(repo.root, rel));
const toRel = (abs) => path.relative(repo.root, abs).split(path.sep).join("/");
const isInside = (file, dir) => file === dir || file.startsWith(dir + path.sep);

function realpath(file) {
  try {
    return fs.realpathSync.native(file);
  } catch {
    return path.resolve(file);
  }
}

function scriptKindOf(file) {
  if (file.endsWith(".tsx")) return ts.ScriptKind.TSX;
  if (file.endsWith(".jsx")) return ts.ScriptKind.JSX;
  if (/\.[cm]?js$/.test(file)) return ts.ScriptKind.JS;
  return ts.ScriptKind.TS;
}

const EXTENSIONS = [
  [".d.ts", ts.Extension.Dts], [".d.mts", ts.Extension.Dmts], [".d.cts", ts.Extension.Dcts],
  [".tsx", ts.Extension.Tsx], [".ts", ts.Extension.Ts], [".mts", ts.Extension.Mts], [".cts", ts.Extension.Cts],
  [".jsx", ts.Extension.Jsx], [".js", ts.Extension.Js], [".mjs", ts.Extension.Mjs], [".cjs", ts.Extension.Cjs],
];

function extensionOf(file) {
  for (const [suffix, extension] of EXTENSIONS) if (file.endsWith(suffix)) return extension;
  return ts.Extension.Ts;
}

// ---------------------------------------------------------------------------
// open: tsconfig projects, which project owns which file, workspace packages
// ---------------------------------------------------------------------------

function analysisOptions(options) {
  return {
    ...options, allowJs: true, checkJs: false, noEmit: true, skipLibCheck: true,
    declaration: false, declarationMap: false, emitDeclarationOnly: false, composite: false,
    incremental: false, sourceMap: false, noUnusedLocals: false, noUnusedParameters: false,
  };
}

function newProject(configPath, dir, options, included, declarationFiles) {
  const analysis = analysisOptions(options);
  return {
    configPath, dir, options: analysis, included, declarationFiles, rootNames: [], program: null,
    cache: ts.createModuleResolutionCache(dir, (f) => f, analysis),
  };
}

function parseConfig(configPath) {
  try {
    const parsed = ts.getParsedCommandLineOfConfigFile(configPath, {}, {
      ...ts.sys, onUnRecoverableConfigFileDiagnostic() {},
    });
    if (!parsed) return null;
    const fileNames = parsed.fileNames.map((f) => path.resolve(f));
    return newProject(configPath, path.dirname(configPath), parsed.options, new Set(fileNames),
      fileNames.filter((f) => /\.d\.[cm]?ts$/.test(f)));
  } catch {
    return null;
  }
}

function compareRanks(a, b) {
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] - b[i];
  return 0;
}

// The config that lists the file wins; then the deepest; then a real project
// over a solution-style one ("files": []), then plain tsconfig.json.
function projectFor(file, projects) {
  let best = null;
  let bestRank = null;
  for (const p of projects) {
    const includes = p.included.has(file);
    if (!includes && !isInside(file, p.dir)) continue;
    const rank = [includes ? 1 : 0, p.dir.length, p.included.size > 0 ? 1 : 0,
      path.basename(p.configPath) === "tsconfig.json" ? 1 : 0];
    if (!best || compareRanks(rank, bestRank) > 0) [best, bestRank] = [p, rank];
  }
  return best;
}

function open({ root, files, tsconfigs, workspaces }) {
  repo = {
    root: path.resolve(root), files: new Set(), projects: [], projectOf: new Map(),
    workspaces: new Map(), defaultProject: null, programs: [],
  };
  for (const rel of files) repo.files.add(toAbs(rel));
  repo.projects = tsconfigs.map((rel) => parseConfig(toAbs(rel))).filter(Boolean);
  repo.defaultProject = newProject(null, repo.root, DEFAULT_OPTIONS, new Set(), []);
  for (const [name, dir] of Object.entries(workspaces)) repo.workspaces.set(name, toAbs(dir));
  for (const file of repo.files) {
    const project = projectFor(file, repo.projects) ?? repo.defaultProject;
    repo.projectOf.set(file, project);
    project.rootNames.push(file);
  }
  for (const p of repo.projects) p.rootNames.push(...p.declarationFiles);
  return { projects: repo.projects.length };
}

// ---------------------------------------------------------------------------
// module resolution: TypeScript's own, then workspace packages by name
// (so `@scope/pkg` resolves to its source even when node_modules is missing)
// ---------------------------------------------------------------------------

function sourceCandidates(base) {
  const stem = base.replace(/\.(d\.[cm]?ts|[cm]?tsx?|[cm]?jsx?)$/, "");
  return [...SOURCE_EXTENSIONS.map((e) => stem + e), ...SOURCE_EXTENSIONS.map((e) => path.join(stem, "index" + e))];
}

function firstRepoFile(candidates) {
  for (const c of candidates) if (repo.files.has(c)) return c;
  return null;
}

function packageEntry(dir) {
  let manifest = {};
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(dir, "package.json"), "utf8"));
  } catch {
    // no manifest: fall back to the usual entry files
  }
  const entries = [manifest.source, manifest.types, manifest.typings, manifest.module, manifest.main]
    .filter((e) => typeof e === "string");
  const bases = [];
  for (const entry of entries) bases.push(entry, entry.replace(/^(\.\/)?(dist|lib|build|out)\//, "src/"));
  bases.push("src/index", "index");
  for (const base of bases) {
    const hit = firstRepoFile(sourceCandidates(path.join(dir, base)));
    if (hit) return hit;
  }
  return null;
}

function resolveWorkspace(specifier) {
  for (const [name, dir] of repo.workspaces) {
    if (specifier === name) return packageEntry(dir);
    if (specifier.startsWith(name + "/")) {
      const sub = specifier.slice(name.length + 1);
      return firstRepoFile([...sourceCandidates(path.join(dir, sub)), ...sourceCandidates(path.join(dir, "src", sub))]);
    }
  }
  return null;
}

function tsResolve(specifier, containingFile, project) {
  return ts.resolveModuleName(specifier, containingFile, project.options, ts.sys, project.cache).resolvedModule;
}

// A repo source file, or null when the import leads outside the repo (a library) or nowhere.
function resolveToRepoFile(specifier, containingFile) {
  const project = repo.projectOf.get(containingFile) ?? repo.defaultProject;
  const resolved = tsResolve(specifier, containingFile, project);
  if (resolved) {
    const real = realpath(resolved.resolvedFileName);
    if (repo.files.has(real)) return real;
  }
  return resolveWorkspace(specifier);
}

function resolveForProgram(specifier, containingFile, project) {
  const resolved = tsResolve(specifier, containingFile, project);
  if (resolved) {
    const real = realpath(resolved.resolvedFileName);
    if (repo.files.has(real)) return { ...resolved, resolvedFileName: real, isExternalLibraryImport: false };
  }
  const workspaceFile = resolveWorkspace(specifier);
  if (workspaceFile) return { resolvedFileName: workspaceFile, extension: extensionOf(workspaceFile), isExternalLibraryImport: false };
  return resolved;
}

function programOf(project) {
  const cached = repo.programs.indexOf(project);
  if (cached >= 0) repo.programs.splice(cached, 1);
  repo.programs.push(project);
  if (!project.program) {
    const host = ts.createCompilerHost(project.options, true);
    host.resolveModuleNameLiterals = (literals, containingFile) =>
      literals.map((literal) => ({ resolvedModule: resolveForProgram(literal.text, containingFile, project) }));
    project.program = ts.createProgram({ rootNames: project.rootNames, options: project.options, host });
  }
  while (repo.programs.length > MAX_CACHED_PROGRAMS) repo.programs.shift().program = null;
  return project.program;
}

// ---------------------------------------------------------------------------
// qualified names: which declarations are symbols on the map, and their names
// ---------------------------------------------------------------------------

function unwrap(expr) {
  while (expr && (ts.isParenthesizedExpression(expr) || ts.isAsExpression(expr) || ts.isSatisfiesExpression(expr)
    || ts.isTypeAssertionExpression(expr) || ts.isNonNullExpression(expr))) expr = expr.expression;
  return expr;
}

const isFunctionLike = (expr) => !!expr && (ts.isArrowFunction(expr) || ts.isFunctionExpression(expr));
const isTopLevel = (statement) => !!statement && !!statement.parent && ts.isSourceFile(statement.parent);
const isAssignment = (node) => ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken;

function nameText(name) {
  if (!name) return null;
  if (ts.isIdentifier(name) || ts.isPrivateIdentifier(name) || ts.isStringLiteral(name) || ts.isNumericLiteral(name)) return name.text;
  return null; // computed names
}

function isModuleExports(expr) {
  return ts.isPropertyAccessExpression(expr) && ts.isIdentifier(expr.expression)
    && expr.expression.text === "module" && expr.name.text === "exports";
}

// `exports.x` or `module.exports.x` -> "x"
function exportsMemberName(expr) {
  if (!ts.isPropertyAccessExpression(expr)) return null;
  const target = expr.expression;
  return (ts.isIdentifier(target) && target.text === "exports") || isModuleExports(target) ? expr.name.text : null;
}

// The qualified name of whatever an expression (class, object, function) is the value of:
// "" when it is `module.exports` itself (its members are the module's top level), null when unnamed.
function ownerOf(expr) {
  let node = expr;
  while (node.parent && (ts.isParenthesizedExpression(node.parent) || ts.isAsExpression(node.parent)
    || ts.isSatisfiesExpression(node.parent) || ts.isTypeAssertionExpression(node.parent)
    || ts.isNonNullExpression(node.parent))) node = node.parent;
  const parent = node.parent;
  if (!parent) return null;
  if (ts.isVariableDeclaration(parent) && parent.initializer === node) return qualOf(parent);
  if (ts.isExportAssignment(parent)) return qualOf(parent);
  if (isAssignment(parent) && parent.right === node && ts.isExpressionStatement(parent.parent) && isTopLevel(parent.parent)) {
    return isModuleExports(parent.left) ? "" : exportsMemberName(parent.left);
  }
  return null;
}

function classQualOf(cls) {
  if (ts.isClassDeclaration(cls)) return qualOf(cls);
  const owner = ownerOf(cls);
  return owner ? owner : null;
}

function qualOf(node) {
  if (!node || !node.parent) return null;
  if ((ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node)) && isTopLevel(node)) {
    if (node.name) return node.name.text;
    return ts.getCombinedModifierFlags(node) & ts.ModifierFlags.Default ? "default" : null;
  }
  if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && ts.isVariableStatement(node.parent.parent)
    && isTopLevel(node.parent.parent)) return node.name.text;
  if (ts.isExportAssignment(node) && !node.isExportEquals && isTopLevel(node)) return "default";
  if (isAssignment(node) && ts.isExpressionStatement(node.parent) && isTopLevel(node.parent)) return exportsMemberName(node.left);

  const isMember = ts.isMethodDeclaration(node) || ts.isPropertyDeclaration(node) || ts.isGetAccessorDeclaration(node)
    || ts.isSetAccessorDeclaration(node) || ts.isPropertyAssignment(node) || ts.isShorthandPropertyAssignment(node);
  const member = isMember ? nameText(node.name) : null;
  if (!member) return null;
  if (ts.isClassDeclaration(node.parent) || ts.isClassExpression(node.parent)) {
    const owner = classQualOf(node.parent);
    return owner ? `${owner}.${member}` : null;
  }
  if (ts.isObjectLiteralExpression(node.parent)) {
    const owner = ownerOf(node.parent);
    if (owner === null || owner === undefined) return null;
    return owner === "" ? member : `${owner}.${member}`;
  }
  return null;
}

// ---------------------------------------------------------------------------
// scan: definitions and imports from syntax
// ---------------------------------------------------------------------------

const lineOf = (sf, pos) => sf.getLineAndCharacterOfPosition(pos).line + 1;

function parse(file) {
  return ts.createSourceFile(file, fs.readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true, scriptKindOf(file));
}

function initializerOf(node) {
  if (ts.isVariableDeclaration(node) || ts.isPropertyDeclaration(node) || ts.isPropertyAssignment(node)) return unwrap(node.initializer);
  if (ts.isExportAssignment(node)) return unwrap(node.expression);
  if (ts.isBinaryExpression(node)) return unwrap(node.right);
  return undefined;
}

function functionOf(node) {
  if (ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node)) return node;
  const init = initializerOf(node);
  if (isFunctionLike(init)) return init;
  if (init && ts.isCallExpression(init)) return init.arguments.map(unwrap).find(isFunctionLike); // wrapped: withAuth(async () => ...)
  return undefined;
}

function signatureOf(node, sf) {
  const start = node.getStart(sf);
  let end = node.getEnd();
  const fn = functionOf(node);
  const init = initializerOf(node);
  if (fn && fn.body) end = fn.body.getStart(sf);
  else if (ts.isClassDeclaration(node)) end = node.members.pos;
  else if (init && ts.isClassExpression(init)) end = init.members.pos;
  else if (init && ts.isObjectLiteralExpression(init)) end = init.getStart(sf);
  const text = sf.text.slice(start, Math.min(end, start + 400)).replace(/\s+/g, " ").trim()
    .replace(/(=>|=|\{)\s*$/, "").trim();
  return text.length > 200 ? `${text.slice(0, 199)}…` : text;
}

function docOf(node) {
  const holder = ts.isVariableDeclaration(node) ? node.parent.parent : ts.isBinaryExpression(node) ? node.parent : node;
  try {
    for (const doc of ts.getJSDocCommentsAndTags(holder)) {
      if (!ts.isJSDoc(doc) || !doc.comment) continue;
      const first = (ts.getTextOfJSDocComment(doc.comment) ?? "").trim().split("\n")[0];
      if (first) return first.slice(0, 200);
    }
  } catch {
    // no JSDoc
  }
  return "";
}

function hasFunctionMembers(obj) {
  return obj.properties.some((p) => ts.isMethodDeclaration(p) || (ts.isPropertyAssignment(p) && isFunctionLike(unwrap(p.initializer))));
}

function definitionsOf(sf) {
  const found = new Map(); // qual -> symbol

  function add(node, kind, parent, hasBody = true) {
    const qual = qualOf(node);
    if (!qual) return null;
    const existing = found.get(qual);
    if (existing && (existing.hasBody || !hasBody)) return qual; // keep the implementation over overload signatures
    found.set(qual, {
      qual, kind, parent, hasBody, name: qual.slice(qual.lastIndexOf(".") + 1),
      line: lineOf(sf, node.getStart(sf)), end_line: lineOf(sf, node.getEnd()),
      doc: docOf(node), signature: signatureOf(node, sf),
    });
    return qual;
  }

  function addClass(cls, owner) {
    const qual = add(owner, "class", null);
    if (!qual) return;
    for (const m of cls.members) {
      if (ts.isMethodDeclaration(m)) add(m, "method", qual, !!m.body);
      else if (ts.isPropertyDeclaration(m) && isFunctionLike(unwrap(m.initializer))) add(m, "method", qual);
    }
  }

  function addObjectMembers(obj, parent, kind) {
    for (const p of obj.properties) {
      if (ts.isMethodDeclaration(p)) add(p, kind, parent, !!p.body);
      else if (ts.isPropertyAssignment(p) && isFunctionLike(unwrap(p.initializer))) add(p, kind, parent);
    }
  }

  for (const statement of sf.statements) {
    if (ts.isFunctionDeclaration(statement)) {
      add(statement, "function", null, !!statement.body);
    } else if (ts.isClassDeclaration(statement)) {
      addClass(statement, statement);
    } else if (ts.isVariableStatement(statement)) {
      for (const d of statement.declarationList.declarations) {
        const init = d.initializer && unwrap(d.initializer);
        if (!init || !ts.isIdentifier(d.name)) continue;
        if (isFunctionLike(init)) add(d, "function", null);
        else if (ts.isClassExpression(init)) addClass(init, d);
        else if (ts.isCallExpression(init) && init.arguments.some((a) => isFunctionLike(unwrap(a)))) add(d, "function", null);
        else if (ts.isObjectLiteralExpression(init) && hasFunctionMembers(init)) {
          const qual = add(d, "object", null);
          if (qual) addObjectMembers(init, qual, "method");
        }
      }
    } else if (ts.isExportAssignment(statement) && !statement.isExportEquals) {
      const value = unwrap(statement.expression);
      if (isFunctionLike(value)) add(statement, "function", null);
      else if (ts.isClassExpression(value)) addClass(value, statement);
    } else if (ts.isExpressionStatement(statement) && isAssignment(statement.expression)) {
      const assignment = statement.expression;
      const value = unwrap(assignment.right);
      if (isModuleExports(assignment.left) && ts.isObjectLiteralExpression(value)) addObjectMembers(value, null, "function");
      else if (exportsMemberName(assignment.left) && isFunctionLike(value)) add(assignment, "function", null);
    }
  }
  return [...found.values()].map(({ hasBody, ...symbol }) => symbol);
}

function importSpecifiers(sf) {
  const out = [];
  const push = (literal) => out.push({ specifier: literal.text, line: lineOf(sf, literal.getStart(sf)) });
  const visit = (node) => {
    if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier
      && ts.isStringLiteral(node.moduleSpecifier)) push(node.moduleSpecifier);
    else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)
      && ts.isStringLiteral(node.moduleReference.expression)) push(node.moduleReference.expression);
    else if (ts.isCallExpression(node) && node.arguments.length && ts.isStringLiteralLike(node.arguments[0])
      && ((ts.isIdentifier(node.expression) && node.expression.text === "require")
        || node.expression.kind === ts.SyntaxKind.ImportKeyword)) push(node.arguments[0]);
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return out;
}

function importsOf(sf, file) {
  const firstLine = new Map();
  for (const { specifier, line } of importSpecifiers(sf)) {
    const target = resolveToRepoFile(specifier, file);
    if (target && target !== file && !firstLine.has(target)) firstLine.set(target, line);
  }
  return [...firstLine].map(([target, line]) => ({ file: toRel(target), line }));
}

function syntaxError(sf) {
  const d = sf.parseDiagnostics && sf.parseDiagnostics[0];
  if (!d) return null;
  const line = d.start === undefined ? 0 : lineOf(sf, d.start);
  return `SyntaxError line ${line}: ${ts.flattenDiagnosticMessageText(d.messageText, " ")}`;
}

function scan() {
  const files = {};
  for (const file of repo.files) {
    try {
      const sf = parse(file);
      files[toRel(file)] = {
        symbols: definitionsOf(sf), imports: importsOf(sf, file),
        lines: sf.getLineStarts().length, error: syntaxError(sf),
      };
    } catch (e) {
      files[toRel(file)] = { symbols: [], imports: [], lines: 0, error: String(e && e.message ? e.message : e) };
    }
  }
  return { files };
}

// ---------------------------------------------------------------------------
// calls: where each call goes, according to the type checker
// ---------------------------------------------------------------------------

function isLibraryFile(sf) {
  return sf.isDeclarationFile || sf.fileName.includes("/node_modules/");
}

function skipAliases(symbol, checker) {
  for (let i = 0; i < 10 && symbol && symbol.flags & ts.SymbolFlags.Alias; i++) {
    const next = checker.getAliasedSymbol(symbol);
    if (!next || next === symbol) break;
    symbol = next;
  }
  return symbol;
}

function located(decl, qual) {
  if (!qual) return null;
  const file = path.resolve(decl.getSourceFile().fileName);
  return repo.files.has(file) ? { file: toRel(file), qual } : null;
}

const isLocalFunction = (decl) => ts.isFunctionDeclaration(decl)
  || (ts.isVariableDeclaration(decl) && isFunctionLike(unwrap(decl.initializer)));

// The map symbol a declaration stands for, following `{ foo }` in export objects
// and `const { foo } = require("./x")` to the function itself.
function targetOf(decl, checker, depth = 0) {
  if (!decl || depth > 5) return null;
  if (ts.isShorthandPropertyAssignment(decl)) {
    const value = checker.getShorthandAssignmentValueSymbol(decl);
    return targetOf(value && skipAliases(value, checker).declarations?.[0], checker, depth + 1);
  }
  if (ts.isPropertyAssignment(decl) && ts.isIdentifier(unwrap(decl.initializer))) {
    const value = checker.getSymbolAtLocation(unwrap(decl.initializer));
    return targetOf(value && skipAliases(value, checker).declarations?.[0], checker, depth + 1);
  }
  if (ts.isBindingElement(decl) && ts.isObjectBindingPattern(decl.parent)) {
    const name = decl.propertyName ? nameText(decl.propertyName) : ts.isIdentifier(decl.name) ? decl.name.text : null;
    const type = name && checker.getTypeAtLocation(decl.parent);
    const property = type && checker.getPropertyOfType(type, name);
    return targetOf(property && property.declarations?.[0], checker, depth + 1);
  }
  if (ts.isConstructorDeclaration(decl)) return located(decl, classQualOf(decl.parent));
  const qual = qualOf(decl);
  if (qual) return located(decl, qual);
  if (isLocalFunction(decl)) {
    // A function declared inside another: the call stays inside the symbol that owns it.
    const file = path.resolve(decl.getSourceFile().fileName);
    return repo.files.has(file) ? { file: toRel(file), owners: callerChain(decl) } : null;
  }
  return null;
}

// The module a declaration imports from: `import x from "m"`, `import x = require("m")`,
// `const x = require("m")` / `await import("m")` (possibly destructured or with `.prop`).
function importedFrom(decl) {
  if (ts.isImportSpecifier(decl) || ts.isImportClause(decl) || ts.isNamespaceImport(decl)) {
    let node = decl;
    while (node && !ts.isImportDeclaration(node)) node = node.parent;
    return node ? node.moduleSpecifier.text : null;
  }
  if (ts.isImportEqualsDeclaration(decl) && ts.isExternalModuleReference(decl.moduleReference)) {
    return decl.moduleReference.expression.text;
  }
  if (ts.isVariableDeclaration(decl) && decl.initializer) {
    let init = unwrap(decl.initializer);
    if (ts.isAwaitExpression(init)) init = unwrap(init.expression);
    while (init && ts.isPropertyAccessExpression(init)) init = unwrap(init.expression);
    if (init && ts.isCallExpression(init) && init.arguments.length && ts.isStringLiteralLike(init.arguments[0])
      && ((ts.isIdentifier(init.expression) && init.expression.text === "require")
        || init.expression.kind === ts.SyntaxKind.ImportKeyword)) return init.arguments[0].text;
  }
  return null;
}

// Is the value an expression works on derived from a library? Follows the chain back:
// `searchParams.get()` with `const [searchParams] = useSearchParams()` from react-router,
// or `api.get()` with `export const api = axios.create()` in another repo file.
// Such calls cannot reach repo code, even when the library's types are not installed.
function comesFromLibrary(expr, checker, depth = 0) {
  if (depth > 6) return false;
  let root = unwrap(expr);
  while (root && (ts.isPropertyAccessExpression(root) || ts.isElementAccessExpression(root) || ts.isCallExpression(root)
    || ts.isNewExpression(root) || ts.isAwaitExpression(root))) root = unwrap(root.expression);
  if (!root || !ts.isIdentifier(root)) return false;
  const symbol = checker.getSymbolAtLocation(root);
  let decl = symbol && symbol.declarations && symbol.declarations[0];
  while (decl && ts.isBindingElement(decl)) decl = decl.parent.parent; // destructuring
  if (!decl) return false;
  if (isLibraryFile(decl.getSourceFile())) return true; // a global from the standard library or @types
  const specifier = importedFrom(decl);
  if (specifier !== null) {
    const fromFile = path.resolve(decl.getSourceFile().fileName);
    if (resolveToRepoFile(specifier, fromFile) === null) return true;
    const exported = skipAliases(symbol, checker);
    const target = exported && exported !== symbol && exported.declarations && exported.declarations[0];
    return !!target && valueFromLibrary(target, checker, depth + 1);
  }
  return valueFromLibrary(decl, checker, depth + 1);
}

function valueFromLibrary(decl, checker, depth) {
  while (decl && ts.isBindingElement(decl)) decl = decl.parent.parent;
  if (!decl) return false;
  if (isLibraryFile(decl.getSourceFile())) return true;
  if (ts.isVariableDeclaration(decl) && decl.initializer) return comesFromLibrary(decl.initializer, checker, depth);
  if (ts.isExportAssignment(decl)) return comesFromLibrary(decl.expression, checker, depth);
  return false;
}

function resolveCall(node, callee, checker) {
  let nameNode = unwrap(callee);
  if (ts.isPropertyAccessExpression(nameNode)) nameNode = nameNode.name;
  let symbol;
  if (callee.kind === ts.SyntaxKind.SuperKeyword) {
    const signature = checker.getResolvedSignature(node);
    const target = signature && signature.declaration && targetOf(signature.declaration, checker);
    return { name: null, resolution: target ? { target } : {} };
  }
  const name = ts.isIdentifier(nameNode) || ts.isPrivateIdentifier(nameNode) ? nameNode.text : null;
  try {
    symbol = checker.getSymbolAtLocation(nameNode);
  } catch {
    symbol = undefined;
  }
  symbol = symbol && skipAliases(symbol, checker);
  const declarations = (symbol && symbol.declarations) || [];
  if (!declarations.length) {
    return { name, resolution: comesFromLibrary(callee, checker) ? { external: true } : {} };
  }
  const targets = new Map();
  let external = false;
  for (const decl of declarations) {
    if (isLibraryFile(decl.getSourceFile())) {
      external = true;
      continue;
    }
    const target = targetOf(decl, checker);
    if (target) targets.set(JSON.stringify(target), target);
  }
  if (targets.size === 1) return { name, resolution: { target: [...targets.values()][0] } };
  if (targets.size > 1) return { name, resolution: { candidates: [...targets.values()] } };
  if (external) return { name, resolution: { external: true } };
  // Declared in the repo but not a symbol on the map (a parameter, an `any`): where does its value come from?
  return { name, resolution: comesFromLibrary(callee, checker) ? { external: true } : {} };
}

function callerChain(node) {
  const chain = [];
  for (let p = node.parent; p; p = p.parent) {
    const qual = ts.isClassDeclaration(p) || ts.isClassExpression(p) ? classQualOf(p) : qualOf(p);
    if (qual) chain.push(qual);
  }
  return chain;
}

const isComponentTag = (tag) => (ts.isIdentifier(tag) && /^[A-Z]/.test(tag.text)) || ts.isPropertyAccessExpression(tag);

function callsIn(sf, checker) {
  const sites = [];
  const inherits = [];
  const visit = (node) => {
    let callee = null;
    let form = null;
    if (ts.isCallExpression(node) && node.expression.kind !== ts.SyntaxKind.ImportKeyword) [callee, form] = [node.expression, "call"];
    else if (ts.isNewExpression(node)) [callee, form] = [node.expression, "new"];
    else if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) && isComponentTag(node.tagName)) [callee, form] = [node.tagName, "jsx"];
    if (callee) {
      const { name, resolution } = resolveCall(node, callee, checker);
      if (form === "call" && ts.isPropertyAccessExpression(unwrap(callee))) form = "method";
      sites.push({ line: lineOf(sf, node.getStart(sf)), callers: callerChain(node), name, form, ...resolution });
    }
    if ((ts.isClassDeclaration(node) || ts.isClassExpression(node)) && node.heritageClauses) {
      const cls = classQualOf(node);
      for (const clause of node.heritageClauses) {
        if (!cls || clause.token !== ts.SyntaxKind.ExtendsKeyword) continue;
        for (const type of clause.types) {
          const { resolution } = resolveCall(type, type.expression, checker);
          if (resolution.target) inherits.push({ cls, base: resolution.target, line: lineOf(sf, type.getStart(sf)) });
        }
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return { sites, inherits };
}

function calls({ files }) {
  const byProject = new Map();
  for (const rel of files) {
    const file = toAbs(rel);
    const project = repo.projectOf.get(file) ?? repo.defaultProject;
    if (!byProject.has(project)) byProject.set(project, []);
    byProject.get(project).push(file);
  }
  const out = {};
  for (const [project, list] of byProject) {
    const program = programOf(project);
    const checker = program.getTypeChecker();
    for (const file of list) {
      const sf = program.getSourceFile(file);
      try {
        out[toRel(file)] = sf ? callsIn(sf, checker) : { sites: [], inherits: [], error: "not part of its TypeScript program" };
      } catch (e) {
        out[toRel(file)] = { sites: [], inherits: [], error: String(e && e.message ? e.message : e) };
      }
    }
  }
  return { files: out };
}

// ---------------------------------------------------------------------------
// protocol
// ---------------------------------------------------------------------------

const METHODS = { open, scan, calls };

const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
input.on("line", (line) => {
  if (!line.trim()) return;
  let request;
  try {
    request = JSON.parse(line);
  } catch {
    return;
  }
  let response;
  try {
    const method = METHODS[request.method];
    if (!method) throw new Error(`unknown method ${request.method}`);
    if (request.method !== "open" && !repo) throw new Error("call open first");
    response = { id: request.id, result: method(request.params || {}) };
  } catch (e) {
    response = { id: request.id, error: String(e && e.stack ? e.stack : e) };
  }
  process.stdout.write(JSON.stringify(response) + "\n");
});
