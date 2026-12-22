/* The pinned TypeScript resolver owns each route decision. Vue TSC owns program membership. */
const fs = require('node:fs')
const { createHash } = require('node:crypto')
const path = require('node:path')
const { createRequire } = require('node:module')

const CONDITION = 'comfy-app-mode-declarations'
const PACKAGE = 'packages/design-system'
const DIRECTORY = ['dist-app-mode-types', 'dist-types']
const MAX_METADATA = 8 * 1024 * 1024
const MAX_ROUTES = 250
const MAX_FILES = 20_000
const MAX_DECLARATIONS = 2_048
const MAX_DECLARATION_BYTES = 24 * 1024 * 1024
const declaration = /\.d\.(?:ts|mts|cts)$/

function expect(ok, code) {
  if (!ok) throw new Error(code)
}

function readText(file) {
  const info = fs.lstatSync(file)
  expect(info.isFile() && info.size <= MAX_METADATA, 'metadata-size-or-type')
  return fs.readFileSync(file, 'utf8')
}

function json(file) {
  return JSON.parse(readText(file))
}

function write(file, data) {
  fs.writeFileSync(file, JSON.stringify(data) + '\n', { flag: 'wx' })
}

function below(parent, child) {
  const relative = path.relative(parent, child)
  return !!relative && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
}

function canonicalUnder(root, input) {
  expect(path.isAbsolute(input), 'non-absolute-member')
  const actual = fs.realpathSync(input)
  expect(below(root, actual) && fs.statSync(actual).isFile(), 'member-outside-workspace')
  return actual
}

function declarationInventory(packageRoot) {
  const result = new Map()
  const pending = DIRECTORY.map(name => path.join(packageRoot, name))
  let visited = 0
  let bytes = 0
  while (pending.length) {
    const dir = pending.pop()
    expect(fs.lstatSync(dir).isDirectory() && fs.realpathSync(dir) === dir, 'unowned-declaration-directory')
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      expect(++visited <= MAX_DECLARATIONS, 'declaration-inventory-bound')
      const child = path.join(dir, entry.name)
      if (entry.isDirectory()) pending.push(child)
      else if (entry.isFile() && declaration.test(entry.name)) {
        bytes += fs.statSync(child).size
        expect(bytes <= MAX_DECLARATION_BYTES, 'declaration-byte-bound')
        result.set(child, createHash('sha256').update(fs.readFileSync(child)).digest('hex'))
      }
      else expect(entry.isFile() && dir === path.join(packageRoot, 'dist-types') && entry.name === '.tsbuildinfo',
        'unexpected-declaration-output')
    }
  }
  expect(result.size > 0, 'empty-declaration-inventory')
  return result
}

function compilerOptions(root, ts) {
  const file = path.join(root, 'tsconfig.app-mode-declarations.json')
  const raw = json(file)
  expect(JSON.stringify(raw) === JSON.stringify({ extends: './tsconfig.json', compilerOptions: { customConditions: [CONDITION] } }),
    'overlay-scope-drift')
  const dir = root.replaceAll('\\', '/')
  const config = ts.parseJsonConfigFileContent(raw, { ...ts.sys, readDirectory: () => [] }, dir, undefined, file)
  expect(config.errors.every(error => error.code === 18003) && config.options.moduleResolution === ts.ModuleResolutionKind.Bundler,
    'overlay-config-invalid')
  return config.options
}

function readRoutes(root, packageRoot, ts, options, inventory, declarations) {
  const runtime = createRequire(path.join(root, 'src/main.ts'))
  const conditional = json(path.join(packageRoot, 'package.json')).exports
  const routes = Object.entries(inventory.routes).filter(([, row]) => row.appFiles.length)
  expect(routes.length > 0 && routes.length <= MAX_ROUTES, 'route-count-bound')
  const cache = ts.createModuleResolutionCache(root, value => ts.sys.useCaseSensitiveFileNames ? value : value.toLowerCase(), options)
  const expected = []
  let edges = 0
  for (const [specifier, row] of routes) {
    expect(specifier.startsWith('@comfyorg/design-system/'), 'unexpected-specifier')
    const route = conditional[row.key]
    const declared = Object.hasOwn(route, CONDITION) ? row.emit : row.currentTypes
    expect(typeof declared === 'string' && declaration.test(declared), 'missing-expected-declaration-route')
    const target = path.resolve(packageRoot, declared)
    expect(declarations.has(target), 'missing-declaration-target')
    const fallback = canonicalUnder(root, runtime.resolve(specifier))
    expect(fallback === path.resolve(packageRoot, row.runtime), 'runtime-export-route-drift')
    const importers = new Set()
    for (const importer of row.appFiles) {
      expect(++edges <= MAX_FILES, 'import-resolution-bound')
      const source = canonicalUnder(root, path.resolve(root, importer))
      expect(!below(packageRoot, source), 'unexpected-package-entry-consumer')
      const found = ts.resolveModuleName(specifier, source, options, ts.sys, cache, undefined, ts.ModuleKind.ESNext).resolvedModule
      expect(found && canonicalUnder(root, found.resolvedFileName) === target, 'declaration-resolution-fallback')
      importers.add(source)
    }
    expected.push({ target, importers: [...importers] })
  }
  return { expected, edges }
}

function strictDependencyRoots(root, packageRoot, scratch, ts, options) {
  const designManifest = path.join(packageRoot, 'package.json')
  const fromDesign = createRequire(designManifest)
  const fromVueUse = createRequire(canonicalUnder(root, fromDesign.resolve('@vueuse/core/package.json')))
  const bluetoothManifest = canonicalUnder(root, fromVueUse.resolve('@types/web-bluetooth/package.json'))
  const bluetoothPackage = json(bluetoothManifest)
  expect(bluetoothPackage.name === '@types/web-bluetooth' && bluetoothPackage.version === '0.0.21' &&
    bluetoothPackage.types === 'index.d.ts', 'bluetooth-ambient-pin-drift')
  const bluetooth = canonicalUnder(root, path.join(path.dirname(bluetoothManifest), bluetoothPackage.types))

  function resolveDeclaration(specifier, importer) {
    const resolution = ts.resolveModuleName(specifier, importer, options, ts.sys, undefined, undefined,
      ts.ModuleKind.ESNext).resolvedModule
    expect(resolution && declaration.test(resolution.resolvedFileName), 'strict-dependency-resolution-failed')
    return canonicalUnder(root, resolution.resolvedFileName)
  }

  // Match the same public date declaration seen by Reka. The adapter only participates in the strict closure.
  const rekaEntry = resolveDeclaration('reka-ui', designManifest)
  const rekaDirectory = path.dirname(rekaEntry)
  const rekaPackage = json(path.join(rekaDirectory, '../package.json'))
  expect(rekaPackage.name === 'reka-ui' && rekaPackage.version === '2.11.0', 'reka-declaration-pin-drift')
  const rekaDateUser = canonicalUnder(root, path.join(rekaDirectory, 'index2.d.ts'))
  const dateEntry = resolveDeclaration('@internationalized/date', rekaDateUser)
  const datePackage = json(path.resolve(path.dirname(dateEntry), '../../../package.json'))
  expect(datePackage.name === '@internationalized/date' && datePackage.version === '3.12.2', 'date-declaration-pin-drift')

  const modules = path.join(root, 'node_modules')
  expect(fs.realpathSync(modules) === modules, 'strict-dependency-root-not-physical')
  const shim = path.join(modules, path.basename(scratch) + '-date-compat.d.mts')
  const dateSpecifier = './' + path.relative(modules, dateEntry).replaceAll(path.sep, '/').replace(/\.d\.ts$/, '.js')
  expect(resolveDeclaration(dateSpecifier, shim) === dateEntry, 'date-compatibility-module-drift')
  const template = readText(path.join(__dirname, 'date-closure-compat.d.mts'))
  const bareSpecifier = "'@internationalized/date'"
  expect(template.split(bareSpecifier).length === 3, 'date-compatibility-template-drift')
  fs.writeFileSync(shim, template.replaceAll(bareSpecifier, JSON.stringify(dateSpecifier)), { flag: 'wx' })
  return [bluetooth, shim]
}

function prepare(root, packageRoot, inventoryPath, scratch, fixture) {
  const fromVue = createRequire(fs.realpathSync(path.join(root, 'node_modules/vue-tsc/bin/vue-tsc.js')))
  const ts = fromVue('typescript')
  expect(fromVue('../package.json').version === '3.3.11' && ts.version === '6.0.3', 'compiler-pin-drift')
  const inventoryText = readText(inventoryPath)
  if (!fixture) expect(createHash('sha256').update(inventoryText).digest('hex') ===
    'e29b535efb1192fc1b194bc93b0328620d4b3a700215af102b669f9ebfcef9f4', 'inventory-digest-drift')
  const inventory = JSON.parse(inventoryText)
  if (!fixture) expect(inventory.tree === '87f441fac51ef8520e7231b0701d43713f6a083e', 'inventory-tree-drift')
  const options = compilerOptions(root, ts)
  const declarations = declarationInventory(packageRoot)
  const { expected, edges } = readRoutes(root, packageRoot, ts, options, inventory, declarations)
  const snapshot = [...declarations].sort(([left], [right]) => left.localeCompare(right))
  const dependencies = fixture ? [] : strictDependencyRoots(root, packageRoot, scratch, ts, options)
  write(path.join(scratch, 'inventory.json'), { expected, declarations: snapshot, strictRoots: dependencies })
  write(path.join(scratch, 'strict-closure.json'), {
    extends: path.join(root, 'tsconfig.app-mode-declarations.json'),
    compilerOptions: {
      types: [], noEmit: true, skipLibCheck: false, noUncheckedSideEffectImports: true,
      tsBuildInfoFile: path.join(scratch, 'closure-check.tsbuildinfo'),
    },
    include: [], exclude: [], files: [...snapshot.map(([file]) => file), ...dependencies],
  })
  return { routeCount: expected.length, importerEdges: edges, emittedDeclarations: declarations.size }
}

function listedFiles(root, listing) {
  const names = readText(listing).split(/\r?\n/).filter(Boolean)
  expect(names.length > 0 && names.length <= MAX_FILES, 'member-count-bound')
  return new Set(names.map(file => canonicalUnder(root, file)))
}

function membership(root, packageRoot, scratch, listing, mode, baselineListing) {
  const inputs = json(path.join(scratch, 'inventory.json'))
  const expected = new Map(inputs.declarations)
  const emitted = declarationInventory(packageRoot)
  expect(emitted.size === expected.size && [...emitted].every(([file, digest]) => expected.get(file) === digest),
    'declaration-bytes-drift')
  const files = listedFiles(root, listing)
  let activeRoutes = 0
  let activeConsumers = 0
  let preservedWorkspaceSources = 0
  if (mode === 'closure') {
    for (const file of files) expect(declaration.test(file), 'transitive-implementation-reentry')
    for (const file of emitted.keys()) expect(files.has(file), 'declaration-closure-dropped-root')
    for (const file of inputs.strictRoots) expect(files.has(file), 'strict-dependency-root-dropped')
  }
  for (const file of files) {
    if (below(packageRoot, file)) expect(emitted.has(file), 'design-system-source-fallback')
  }
  if (mode === 'consumer') {
    expect(baselineListing, 'missing-baseline-membership')
    const baseline = listedFiles(root, baselineListing)
    for (const file of baseline) {
      if (below(packageRoot, file) || path.relative(root, file).split(path.sep).includes('node_modules') || declaration.test(file)) continue
      expect(files.has(file), 'application-workspace-source-dropped')
      preservedWorkspaceSources++
    }
    for (const row of inputs.expected) {
      const active = row.importers.filter(importer => baseline.has(importer))
      for (const importer of active) expect(files.has(importer), 'application-importer-dropped')
      if (active.length) {
        expect(files.has(row.target), 'application-declaration-unobserved')
        activeRoutes++
        activeConsumers += active.length
      }
    }
    expect(activeRoutes > 0, 'no-active-inventoried-design-system-route')
  }
  return { members: files.size, emittedMembers: [...emitted.keys()].filter(file => files.has(file)).length,
    activeRoutes, activeConsumers, preservedWorkspaceSources,
    ...(mode === 'consumer' ? { routeScope: 'design-system', globalSemanticParity: 'unverified' } : {}) }
}

try {
  const [mode, workspace, scratch, input, option, optionalFixture] = process.argv.slice(2)
  expect(['prepare', 'closure', 'consumer'].includes(mode), 'unknown-guard-mode')
  const baseline = mode === 'consumer' ? option : undefined
  const fixtureFlag = mode === 'consumer' ? optionalFixture : option
  const fixture = fixtureFlag === '--fixture'
  expect(fixtureFlag === undefined || fixture, 'unexpected-guard-argument')
  const root = fs.realpathSync(workspace)
  const packageRoot = fs.realpathSync(path.join(root, 'node_modules/@comfyorg/design-system'))
  expect(below(root, packageRoot) && (fixture || packageRoot === path.join(root, PACKAGE)), 'package-root-drift')
  const summary = mode === 'prepare'
    ? prepare(root, packageRoot, input, scratch, fixture)
    : membership(root, packageRoot, scratch, input, mode, baseline)
  process.stdout.write(JSON.stringify({ mode, fixture, ...summary }) + '\n')
} catch (error) {
  const code = /^[a-z-]+$/.test(error.message) ? error.message : 'invalid-or-unreadable-input'
  process.stderr.write(JSON.stringify({ status: 'failed', code }) + '\n')
  process.exitCode = 1
}
