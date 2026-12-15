import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { PassThrough } from 'node:stream'
import { finished } from 'node:stream/promises'
import { EventEmitter } from 'node:events'
import { CancellationToken } from 'builder-util-runtime'
import { execFileSync } from 'node:child_process'
import crypto from 'node:crypto'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const { DataSplitter } = require('electron-updater/out/differentialDownloader/DataSplitter')
const { executeTasksUsingMultipleRangeRequests } = require(
  'electron-updater/out/differentialDownloader/multipleRangeDownloader'
)
const { coalesceSingleRangeOperations } = require(
  'electron-updater/out/differentialDownloader/DifferentialDownloader'
)
const { GenericDifferentialDownloader } = require(
  'electron-updater/out/differentialDownloader/GenericDifferentialDownloader'
)
const { ProgressDifferentialDownloadCallbackTransform } = require(
  'electron-updater/out/differentialDownloader/ProgressDifferentialDownloadCallbackTransform'
)

test('postinstall remains byte-for-byte idempotent after all native patches', async () => {
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
  const files = [
    'out/differentialDownloader/DataSplitter.js',
    'out/differentialDownloader/multipleRangeDownloader.js',
    'out/differentialDownloader/DifferentialDownloader.js',
    'out/differentialDownloader/ProgressDifferentialDownloadCallbackTransform.js',
    'out/AppUpdater.js'
  ].map((name) => path.join(root, 'node_modules/electron-updater', name))
  const before = await Promise.all(files.map((file) => fs.readFile(file)))
  for (let run = 0; run < 2; run++)
    execFileSync(process.execPath, [path.join(root, 'scripts/patch-electron-updater.mjs')], {
      stdio: 'pipe'
    })
  const after = await Promise.all(files.map((file) => fs.readFile(file)))
  assert.deepEqual(after, before)
})

for (const packetSize of [1, 2, 3, 5, 16, 64, 4096]) {
  test(`multipart download survives ${packetSize}-byte packets, EOF and epilogue`, async (t) => {
    const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'poe-multipart-'))
    const old = path.join(dir, 'old.bin')
    await fs.writeFile(old, 'ABCDEFGHI')
    const handle = await fs.open(old, 'r')
    t.after(async () => {
      await handle.close()
      await fs.rm(dir, { recursive: true })
    })
    const data = [Buffer.from('alpha123'), Buffer.from('beta')]
    const tasks = [
      { kind: 0, start: 0, end: 3 },
      { kind: 1, start: 3, end: 11 },
      { kind: 0, start: 3, end: 6 },
      { kind: 1, start: 14, end: 18 },
      { kind: 0, start: 6, end: 9 }
    ]
    const out = new PassThrough()
    const output: Buffer[] = []
    out.on('data', (bytes) => output.push(bytes))
    let completions = 0
    const splitter = new DataSplitter(
      out,
      { tasks, start: 0, end: 5, oldFileFd: handle.fd },
      new Map([
        [0, 1],
        [1, 3]
      ]),
      'boundary',
      data.map((b) => b.length),
      () => completions++,
      12
    )
    const response = Buffer.concat([
      ...data.flatMap((body, i) => [
        Buffer.from(
          `--boundary\r\nContent-Type: application/octet-stream\r\nContent-Range: bytes ${tasks[i * 2 + 1].start}-${tasks[i * 2 + 1].end - 1}/21\r\n\r\n`
        ),
        body,
        Buffer.from('\r\n')
      ]),
      Buffer.from('--boundary--\r\n')
    ])
    const done = finished(splitter, { signal: AbortSignal.timeout(3000) })
    for (let at = 0; at < response.length; at += packetSize)
      await new Promise<void>((resolve, reject) =>
        splitter.write(response.subarray(at, at + packetSize), (error: Error | null) =>
          error ? reject(error) : resolve()
        )
      )
    // A separate epilogue packet must acknowledge its write callback too.
    await new Promise<void>((resolve, reject) =>
      splitter.write(Buffer.from('epilogue'), (error: Error | null) =>
        error ? reject(error) : resolve()
      )
    )
    splitter.end()
    await done
    assert.equal(completions, 1)
    assert.equal(Buffer.concat(output).toString(), 'ABCalpha123DEFbetaGHI')
    out.destroy()
  })
}

test('truncated multipart data fails instead of completing a corrupt installer', async (t) => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'poe-multipart-'))
  const old = path.join(dir, 'old.bin')
  await fs.writeFile(old, 'ABC')
  const handle = await fs.open(old, 'r')
  t.after(async () => {
    await handle.close()
    await fs.rm(dir, { recursive: true })
  })
  const out = new PassThrough()
  out.resume()
  let completed = false
  const splitter = new DataSplitter(
    out,
    { tasks: [{ kind: 1, start: 0, end: 10 }], start: 0, end: 1, oldFileFd: handle.fd },
    new Map([[0, 0]]),
    'boundary',
    [10],
    () => {
      completed = true
    },
    10
  )
  const done = finished(splitter, { signal: AbortSignal.timeout(3000) })
  splitter.end('--boundary\r\nContent-Range: bytes 0-9/10\r\n\r\nshort')
  await assert.rejects(done, /Incomplete multipart/)
  assert.equal(completed, false)
  out.destroy()
})

test('cancellation stays attached after Electron closes the request side of a streaming response', async () => {
  const token = new CancellationToken()
  const response = Object.assign(new PassThrough(), {
    statusCode: 206,
    headers: { 'content-type': 'multipart/byteranges; boundary=boundary' }
  })
  let aborted = false
  const request = Object.assign(new EventEmitter(), {
    abort() {
      aborted = true
      request.emit('abort')
      response.destroy()
    },
    end() {
      request.emit('response', response)
      request.emit('close')
      response.write('--boundary\r\nContent-Range: bytes 0-9/20\r\n\r\nx')
    }
  })
  const out = new PassThrough()
  out.resume()
  const failed = new Promise<Error>((resolve) => {
    const worker = executeTasksUsingMultipleRangeRequests(
      {
        fileMetadataBuffer: null,
        options: { cancellationToken: token },
        createRequestOptions: () => ({ headers: {} }),
        httpExecutor: {
          createRequest(_options: unknown, callback: (...args: unknown[]) => void) {
            request.on('response', callback)
            return request
          },
          addErrorAndTimeoutHandlers() {}
        }
      },
      [
        { kind: 1, start: 0, end: 10 },
        { kind: 1, start: 10, end: 20 }
      ],
      out,
      0,
      resolve
    )
    worker(0)
  })
  token.cancel()
  const error = await failed
  assert.equal(error.message, 'cancelled')
  assert.equal(aborted, true)
  assert.equal(token.listenerCount('cancel'), 0)
  out.destroy()
})

test('single-range coalescing merges small copy gaps while preserving large copies and exact bytes', () => {
  const ops = [
    { kind: 0, start: 0, end: 1000 }, // leading copy
    { kind: 1, start: 1000, end: 2000 }, // dl 1
    { kind: 0, start: 1000, end: 1500 }, // small 500B gap
    { kind: 1, start: 2500, end: 3500 }, // dl 2
    { kind: 0, start: 1500, end: 1500 + 100_000 }, // large 100KB copy (> 64KB)
    { kind: 1, start: 103_500, end: 104_500 }, // dl 3
    { kind: 0, start: 200_000, end: 201_000 } // trailing copy
  ]
  const coalesced = coalesceSingleRangeOperations(ops, 64 * 1024)
  assert.deepEqual(coalesced, [
    { kind: 0, start: 0, end: 1000 },
    { kind: 1, start: 1000, end: 3500 },
    { kind: 0, start: 1500, end: 101_500 },
    { kind: 1, start: 103_500, end: 104_500 },
    { kind: 0, start: 200_000, end: 201_000 }
  ])
})

test('single-range differential download coalesces gaps, aborts cleanly on cancel, rejects HTTP 200, and catches baseline mismatch', async (t) => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'poe-single-range-'))
  t.after(() => fs.rm(dir, { recursive: true, force: true }))
  // Build old & new files with two small changes separated by a 10-byte unchanged gap
  const oldBytes = Buffer.from('AAAAAAAAAAbbbbbbbbbbCCCCCCCCCCddddddddddEEEEEEEEEE')
  const newBytes = Buffer.from('AAAAAAAAAA1111111111CCCCCCCCCC2222222222EEEEEEEEEE')
  const oldFile = path.join(dir, 'old.exe')
  const newFile = path.join(dir, 'new.exe')
  await fs.writeFile(oldFile, oldBytes)
  const blockMapFor = (buf: Buffer) => {
    const sizes = [10, 10, 10, 10, 10]
    const checksums: string[] = []
    for (let i = 0; i < 5; i++)
      checksums.push(
        crypto
          .createHash('sha256')
          .update(buf.subarray(i * 10, (i + 1) * 10))
          .digest('base64')
      )
    return { version: '2', files: [{ name: 'file', offset: 0, sizes, checksums }] }
  }
  const oldBm = blockMapFor(oldBytes)
  const newBm = blockMapFor(newBytes)
  const sha512 = crypto.createHash('sha512').update(newBytes).digest('base64')
  const logger = { info() {}, warn() {}, error() {}, debug() {} }

  // 1. Coalesced single-range download succeeds in 1 HTTP request instead of 2
  const ranges: string[] = []
  const progressDeltas: number[] = []
  const token1 = new CancellationToken()
  const okExecutor = {
    createRequest(options: { headers: { range?: string } }, cb: (res: unknown) => void) {
      const req = Object.assign(new EventEmitter(), {
        abort() {},
        end() {
          const range = options.headers.range!
          ranges.push(range)
          const [, s, e] = /^bytes=(\d+)-(\d+)$/.exec(range)!
          const res = Object.assign(new PassThrough(), { statusCode: 206, headers: {} })
          cb(res)
          res.end(newBytes.subarray(Number(s), Number(e) + 1))
        }
      })
      return req
    },
    addErrorAndTimeoutHandlers() {}
  }
  await new GenericDifferentialDownloader(
    { size: newBytes.length, sha512 },
    okExecutor,
    {
      newUrl: new URL('https://mirror.test/app.exe'),
      oldFile,
      newFile,
      logger,
      isUseMultipleRangeRequest: false,
      cancellationToken: token1,
      onProgress: (info: { delta: number }) => progressDeltas.push(info.delta)
    }
  ).download(oldBm, newBm)
  assert.deepEqual(ranges, ['bytes=10-39'])
  assert.deepEqual(await fs.readFile(newFile), newBytes)
  assert.equal(token1.listenerCount('cancel'), 0)
  assert.equal(
    progressDeltas.reduce((a, b) => a + b, 0),
    30
  )

  // 2. Stalled single-range request aborts immediately on cancel with zero leaked listeners
  const token2 = new CancellationToken()
  let aborted = false
  const stalledExecutor = {
    createRequest(_options: unknown, _cb: (res: unknown) => void) {
      const req = Object.assign(new EventEmitter(), {
        abort() {
          aborted = true
        },
        end() {}
      })
      return req
    },
    addErrorAndTimeoutHandlers() {}
  }
  const pending = new GenericDifferentialDownloader(
    { size: newBytes.length, sha512 },
    stalledExecutor,
    {
      newUrl: new URL('https://mirror.test/app.exe'),
      oldFile,
      newFile: path.join(dir, 'cancelled.exe'),
      logger,
      isUseMultipleRangeRequest: false,
      cancellationToken: token2
    }
  ).download(oldBm, newBm)
  setTimeout(() => token2.cancel(), 10)
  await assert.rejects(pending, /cancelled/i)
  assert.equal(aborted, true)
  assert.equal(token2.listenerCount('cancel'), 0)

  // 3. HTTP 200 (server ignored Range header) is rejected immediately
  const status200Executor = {
    createRequest(_options: unknown, cb: (res: unknown) => void) {
      return Object.assign(new EventEmitter(), {
        abort() {},
        end() {
          const res = Object.assign(new PassThrough(), { statusCode: 200, headers: {} })
          cb(res)
          res.end(newBytes)
        }
      })
    },
    addErrorAndTimeoutHandlers() {}
  }
  await assert.rejects(
    new GenericDifferentialDownloader(
      { size: newBytes.length, sha512 },
      status200Executor,
      {
        newUrl: new URL('https://mirror.test/app.exe'),
        oldFile,
        newFile: path.join(dir, 'status200.exe'),
        logger,
        isUseMultipleRangeRequest: false,
        cancellationToken: new CancellationToken()
      }
    ).download(oldBm, newBm),
    /partial content.*200/i
  )

  // 4. Mismatched oldFile size fails fast with ERR_DIFFERENTIAL_BASELINE_MISMATCH
  const wrongOldFile = path.join(dir, 'wrong-old.exe')
  await fs.writeFile(wrongOldFile, Buffer.from('short'))
  await assert.rejects(
    new GenericDifferentialDownloader(
      { size: newBytes.length, sha512 },
      okExecutor,
      {
        newUrl: new URL('https://mirror.test/app.exe'),
        oldFile: wrongOldFile,
        newFile: path.join(dir, 'mismatch.exe'),
        logger,
        isUseMultipleRangeRequest: false,
        cancellationToken: new CancellationToken()
      }
    ).download(oldBm, newBm),
    (err: { code?: string }) => err.code === 'ERR_DIFFERENTIAL_BASELINE_MISMATCH'
  )
})

test('ProgressDifferentialDownloadCallbackTransform resets delta on endRangeDownload and stops when cancelled', () => {
  const token = new CancellationToken()
  const events: { delta: number; transferred: number }[] = []
  const transform = new ProgressDifferentialDownloadCallbackTransform(
    { expectedByteCounts: [5, 5], grandTotal: 10 },
    token,
    (info: { delta: number; transferred: number }) =>
      events.push({ delta: info.delta, transferred: info.transferred })
  )
  transform.beginRangeDownload()
  transform.write(Buffer.alloc(5))
  transform.endRangeDownload()
  transform.beginRangeDownload()
  transform.write(Buffer.alloc(3))
  transform.endRangeDownload()
  token.cancel()
  transform.endRangeDownload()
  assert.deepEqual(events, [
    { delta: 5, transferred: 5 },
    { delta: 3, transferred: 8 }
  ])
})
