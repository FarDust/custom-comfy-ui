/* Parse the actual workspace configs with the same locked TypeScript peer. */
const fs = require('node:fs')
const path = require('node:path')
const { createRequire } = require('node:module')

function expect(ok, code) {
  if (!ok) throw new Error(code)
}

function absentOwned(workspace, name) {
  expect(typeof name === 'string' && path.isAbsolute(name), 'reference-output-not-explicit')
  name = path.normalize(name)
  const relative = path.relative(workspace, name)
  expect(relative.startsWith(`packages${path.sep}`) && !relative.split(path.sep).includes('..'), 'reference-output-outside-packages')
  let cursor = workspace
  for (const segment of relative.split(path.sep)) {
    cursor = path.join(cursor, segment)
    const info = fs.lstatSync(cursor, { throwIfNoEntry: false })
    if (!info) return
    expect(cursor !== name, 'reference-output-already-exists')
    expect(info.isDirectory() && !info.isSymbolicLink(), 'reference-output-parent-not-physical')
  }
}

try {
  const root = fs.realpathSync(process.argv[2])
  const expected = 21
  const fromVue = createRequire(fs.realpathSync(path.join(root, 'node_modules/vue-tsc/bin/vue-tsc.js')))
  const compiler = fromVue('typescript')
  expect(fromVue('../package.json').version === '3.3.11' && compiler.version === '6.0.3', 'reference-compiler-pin-drift')
  function config(file) {
    const normalized = file.replaceAll('\\', '/')
    const read = compiler.readConfigFile(normalized, compiler.sys.readFile)
    expect(!read.error, 'reference-config-read-failed')
    const parsed = compiler.parseJsonConfigFileContent(read.config, { ...compiler.sys, readDirectory: () => [] },
      path.posix.dirname(normalized), {}, normalized)
    expect(parsed.errors.every(error => error.code === 18003), 'reference-config-invalid')
    return parsed
  }
  const solution = config(path.join(root, 'tsconfig.packages.json'))
  const work = [...solution.projectReferences]
  const seen = new Set()
  const outputs = new Set()
  const metadata = new Set()
  expect(work.length === expected, 'direct-reference-count-drift')
  while (work.length) {
    const file = fs.realpathSync(compiler.resolveProjectReferencePath(work.pop()))
    expect(path.relative(root, file).startsWith(`packages${path.sep}`), 'reference-config-outside-packages')
    if (seen.has(file)) continue
    seen.add(file)
    expect(seen.size <= 64, 'transitive-reference-bound')
    const parsed = config(file)
    const options = parsed.options
    expect(options.noEmit !== true && compiler.getEmitDeclarations(options), 'reference-declaration-contract-drift')
    outputs.add(options.outDir)
    if (options.declarationDir) outputs.add(options.declarationDir)
    // Build mode enables incremental metadata by default even without composite.
    metadata.add(compiler.getTsBuildInfoEmitOutputFilePath({ ...options, incremental: true }))
    if (parsed.projectReferences) work.push(...parsed.projectReferences)
  }
  for (const file of [...outputs, ...metadata]) absentOwned(root, file)
  process.stdout.write(JSON.stringify({ directReferences: expected, totalReferences: seen.size,
    absentOutputDirectories: outputs.size, absentBuildInfoPaths: metadata.size }) + '\n')
} catch (error) {
  const code = /^[a-z-]+$/.test(error.message) ? error.message : 'reference-cold-proof-failed'
  process.stderr.write(JSON.stringify({ status: 'failed', code }) + '\n')
  process.exitCode = 1
}
