import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { stageRuntime } from '../src/main/runtime-files'

test('a matching version still repairs missing and damaged files, preserving user data', async (t) => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'poe-engine-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const source = path.join(root, 'package')
  const destination = path.join(root, 'engine')
  const names = ['tools/python/python313.dll', 'tools/poe2_tablet_prices.py', 'worker.ps1']
  const files: Record<string, string> = {}
  for (const name of names) {
    const file = path.join(source, name)
    await fs.mkdir(path.dirname(file), { recursive: true })
    await fs.writeFile(file, 'original')
    files[name] = createHash('sha256').update('original').digest('hex')
  }
  await fs.writeFile(path.join(source, 'manifest.json'), JSON.stringify({ id: 'v1', files }))
  await stageRuntime(source, destination)
  const [dll, script, worker] = names.map((name) => path.join(destination, name))
  await fs.writeFile(dll, 'corrupt!')
  await fs.unlink(script)
  await fs.utimes(worker, 100, 100)
  const backup = path.join(destination, 'output/restore/backup.zip')
  await fs.mkdir(path.dirname(backup), { recursive: true })
  await fs.writeFile(backup, 'keep')
  await stageRuntime(source, destination)
  assert.equal(await fs.readFile(dll, 'utf8'), 'original')
  assert.equal(await fs.readFile(script, 'utf8'), 'original')
  assert.equal((await fs.stat(worker)).mtimeMs, 100000)
  assert.equal(await fs.readFile(backup, 'utf8'), 'keep')
  await fs.writeFile(dll, 'damaged')
  await fs.writeFile(path.join(source, names[0]), 'bad package')
  await assert.rejects(stageRuntime(source, destination), /内置引擎校验失败/)
  assert.equal(await fs.readFile(dll, 'utf8'), 'damaged')
})

test('stageRuntime accepts trailing separators and unnormalized paths', async (t) => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'poe-engine-norm-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const source = path.join(root, 'package')
  const destination = path.join(root, 'engine') + path.sep
  await fs.mkdir(source, { recursive: true })
  await fs.writeFile(path.join(source, 'worker.ps1'), 'ok')
  const files = { 'worker.ps1': createHash('sha256').update('ok').digest('hex') }
  await fs.writeFile(path.join(source, 'manifest.json'), JSON.stringify({ id: 'v1', files }))
  const staged = await stageRuntime(source, destination)
  assert.equal(staged, path.resolve(destination))
  assert.equal(await fs.readFile(path.join(staged, 'worker.ps1'), 'utf8'), 'ok')
})
