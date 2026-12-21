const fs = require('node:fs')
const path = require('node:path')
const { createRequire } = require('node:module')

const maxEntries = 20000
const isDeclaration = /\.d\.(?:ts|mts|cts)$/
const testSupport = /(^|\/)(?:__tests__|__mocks__|__fixtures__|storybook)\/|\.(?:test|spec|stories)\.[^.]+$/

function expect(value, code) {
  if (!value) throw new Error(code)
}

function read(file) {
  const stat = fs.lstatSync(file)
  expect(stat.isFile() && stat.size <= 8 * 1024 * 1024, 'invalid-evidence-file')
  return fs.readFileSync(file, 'utf8')
}

function write(file, value) {
  fs.writeFileSync(file, JSON.stringify(value) + '\n', { flag: 'wx' })
}

function isBelow(parent, candidate) {
  const relative = path.relative(parent, candidate)
  return relative !== '' && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
}

function physicalFiles(lineContent, frontend, emitted) {
  const lines = lineContent.split(/\r?\n/).filter(Boolean)
  expect(lines.length > 0 && lines.length <= maxEntries, 'unexpected-project-members')
  return new Set(lines.map(file => {
    expect(path.isAbsolute(file), 'non-absolute-project-member')
    const resolved = fs.realpathSync(file)
    expect(isBelow(frontend, resolved) || (emitted && isBelow(emitted, resolved) && isDeclaration.test(resolved)),
      'project-member-outside-approved-roots')
    return resolved
  }))
}

function classifyWorkspaceRoots(frontend, files) {
  const roots = { browser: [], auxiliary: [], ambient: [] }
  for (const file of [...files].sort()) {
    expect(isBelow(frontend, file), 'app-root-outside-workspace')
    const relative = path.relative(frontend, file).split(path.sep).join('/')
    if (isDeclaration.test(relative)) roots.ambient.push(file)
    else if (relative.startsWith('src/') && !testSupport.test(relative)) roots.browser.push(file)
    else roots.auxiliary.push(file)
  }
  expect(roots.browser.length > 0 && roots.auxiliary.length > 0 && roots.ambient.length > 0, 'partition-empty')
  return roots
}

function prepare(frontend, scratch, baselineList) {
  const fromVue = createRequire(fs.realpathSync(path.join(frontend, 'node_modules/vue-tsc/bin/vue-tsc.js')))
  const ts = fromVue('typescript')
  const core = fromVue('@vue/language-core')
  const base = path.join(frontend, 'tsconfig.app-mode-declarations.json')
  const { vueOptions } = core.createParsedCommandLine(ts, ts.sys, base.replaceAll('\\', '/'))
  const extensions = core.getAllExtensions(vueOptions).map(extension =>
    ({ extension, isMixedContent: true, scriptKind: ts.ScriptKind.Deferred }))
  const parsed = ts.getParsedCommandLineOfConfigFile(base, undefined, {
    ...ts.sys, onUnRecoverableConfigFileDiagnostic() { throw new Error('app-config-unreadable') }
  }, undefined, undefined, extensions)
  expect(parsed, 'app-config-unparsed')
  const { fileNames, errors } = parsed
  expect(fromVue('../package.json').version === '3.3.11' && ts.version === '6.0.3', 'compiler-pin-drift')
  expect(errors.length === 0 && fileNames.length > 0 && fileNames.length <= maxEntries, 'app-config-invalid')
  const physical = new Set(fileNames.map(file => fs.realpathSync(file)))
  const baseline = physicalFiles(read(baselineList), frontend)
  for (const file of physical) expect(baseline.has(file), 'parsed-root-missing-from-baseline')
  const roots = classifyWorkspaceRoots(frontend, physical)
  const browser = path.join(scratch, 'browser-project.json')
  const auxiliary = path.join(scratch, 'auxiliary-project.json')
  const emitted = path.join(scratch, 'browser-types')
  write(browser, {
    extends: base, include: [], exclude: [], files: [...roots.browser, ...roots.ambient],
    compilerOptions: {
      composite: true, declaration: true, emitDeclarationOnly: true, noEmit: false, noEmitOnError: true,
      outDir: emitted, tsBuildInfoFile: path.join(scratch, 'browser-project.tsbuildinfo')
    }
  })
  write(auxiliary, {
    extends: base, include: [], exclude: [], files: [...roots.auxiliary, ...roots.ambient],
    references: [{ path: browser }],
    compilerOptions: { noEmit: true, tsBuildInfoFile: path.join(scratch, 'auxiliary-project.tsbuildinfo') }
  })
  write(path.join(scratch, 'project-roots.json'), roots)
  return { baselineMembers: baseline.size, browserRoots: roots.browser.length,
    auxiliaryRoots: roots.auxiliary.length, sharedDeclarations: roots.ambient.length }
}

function verify(frontend, scratch, browserList, auxiliaryList) {
  const { browser, auxiliary, ambient } = JSON.parse(read(path.join(scratch, 'project-roots.json')))
  const emitted = fs.realpathSync(path.join(scratch, 'browser-types'))
  expect(isBelow(scratch, emitted), 'browser-declarations-outside-scratch')
  const browserMembers = physicalFiles(read(browserList), frontend, emitted)
  const auxiliaryMembers = physicalFiles(read(auxiliaryList), frontend, emitted)
  for (const file of browser) {
    expect(browserMembers.has(file), 'browser-root-dropped')
    expect(!auxiliaryMembers.has(file), 'browser-source-reentered-auxiliary')
  }
  for (const file of auxiliary) {
    expect(auxiliaryMembers.has(file), 'auxiliary-root-dropped')
    expect(!browserMembers.has(file), 'auxiliary-source-reentered-browser')
  }
  for (const file of ambient) {
    expect(auxiliaryMembers.has(file) && browserMembers.has(file), 'shared-ambient-root-dropped')
  }
  const referenced = [...auxiliaryMembers].filter(file => isBelow(emitted, file))
  expect(referenced.length > 0 && referenced.some(file => file.endsWith('.vue.d.ts')), 'reference-declaration-membership-missing')
  return { browserMembers: browserMembers.size, auxiliaryMembers: auxiliaryMembers.size,
    referencedDeclarations: referenced.length }
}

try {
  const [mode, workspace, stage, first, second] = process.argv.slice(2)
  const frontend = fs.realpathSync(workspace)
  const scratch = fs.realpathSync(stage)
  const result = mode === 'prepare' && !second ? prepare(frontend, scratch, first) :
    mode === 'verify' && second ? verify(frontend, scratch, first, second) : null
  expect(result, 'project-comparator-arguments')
  if (mode === 'prepare') {
    console.log('NCC_APP_REF_PLAN', result.baselineMembers, result.browserRoots, result.auxiliaryRoots, result.sharedDeclarations)
  } else {
    console.log('NCC_APP_REF_MEMBERS', result.browserMembers, result.auxiliaryMembers, result.referencedDeclarations)
  }
} catch (error) {
  const code = /^[a-z-]+$/.test(error.message) ? error.message : 'project-comparator-input-or-filesystem'
  console.error(JSON.stringify({ status: 'failed', stage: 'app-project-comparator', code }))
  process.exitCode = 1
}
