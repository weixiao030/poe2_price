import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const directory = process.argv[2]
  ? path.resolve(process.argv[2])
  : path.join(root, 'node_modules/electron-updater')
const packageInfo = JSON.parse(await fs.readFile(path.join(directory, 'package.json'), 'utf8'))
if (packageInfo.version !== '6.8.9')
  throw new Error(`Unsupported electron-updater version: ${packageInfo.version}`)
async function patchFile(relativePath, replacements) {
  const file = path.join(directory, relativePath)
  let source = (await fs.readFile(file, 'utf8')).replaceAll('\r\n', '\n')
  for (const [original, replacement] of replacements) {
    if (source.includes(replacement)) continue
    if (!source.includes(original))
      throw new Error(
        `electron-updater patch marker missing: ${relativePath}: ${original.slice(0, 70)}`
      )
    source = source.replaceAll(original, replacement)
  }
  await fs.writeFile(file, source, 'utf8')
}
async function patch(name, replacements) {
  return patchFile(path.join('out/differentialDownloader', name + '.js'), replacements)
}
await patch('multipleRangeDownloader', [
  ['const nextOffset = taskOffset + 1000;', 'const nextOffset = taskOffset + 200;'],
  [
    '    const w = (taskOffset) => {',
    `    const total = tasks.reduce((sum, task) => sum + (task.kind === downloadPlanBuilder_1.OperationKind.DOWNLOAD ? task.end - task.start : 0), 0);
    let transferred = 0, delta = 0, lastProgress = Date.now();
    const started = lastProgress;
    const onProgress = (info) => {
        transferred += info.delta;
        delta += info.delta;
        const now = Date.now();
        if (now - lastProgress >= 1000 || transferred === total) {
            differentialDownloader.options.onProgress?.({
                total, transferred, delta, percent: total ? transferred / total * 100 : 100,
                bytesPerSecond: Math.round(transferred * 1000 / Math.max(1, now - started))
            });
            delta = 0;
            lastProgress = now;
        }
    };
    const w = (taskOffset) => {`
  ],
  [
    '    const w = (taskOffset) => {',
    `    const w = (taskOffset) => {
        if (differentialDownloader.options.cancellationToken.cancelled) {
            reject(new builder_util_runtime_1.CancellationError());
            return;
        }`
  ],
  [
    '    differentialDownloader.httpExecutor.addErrorAndTimeoutHandlers(request, reject);',
    `    watchCancellation(request, differentialDownloader.options.cancellationToken, reject);
    differentialDownloader.httpExecutor.addErrorAndTimeoutHandlers(request, reject);`
  ],
  ['}, out, () => w(nextOffset), reject);', '}, out, () => w(nextOffset), reject, onProgress);'],
  [
    'function doExecuteTasks(differentialDownloader, options, out, resolve, reject) {',
    'function doExecuteTasks(differentialDownloader, options, out, resolve, reject, onProgress) {'
  ],
  ['grandTotalBytes, differentialDownloader.options.onProgress);', 'grandTotalBytes, onProgress);'],
  [
    '                    response.pipe(out, {',
    '                    response.on("data", chunk => onProgress({ delta: chunk.length }));\n                    response.pipe(out, {'
  ],
  [
    `        response.on("end", () => {
            setTimeout(() => {
                request.abort();
                reject(new Error("Response ends without calling any handlers"));
            }, 10000);
        });`,
    `        // DataSplitter._final validates EOF; do not leave a delayed abort
        // attached to an already completed multipart request.
        response.on("error", reject);
        response.on("aborted", () => reject(new Error("Multipart response aborted")));`
  ],
  [
    'function checkIsRangesSupported(response, reject) {',
    `function watchCancellation(request, token, reject) {
    const cancel = () => {
        request.abort();
        reject(new builder_util_runtime_1.CancellationError());
    };
    // Electron can close the request's writable side while its response is
    // still streaming. Keep cancellation active until the response ends.
    const cleanup = () => token.removeListener("cancel", cancel);
    request.once("response", response => {
        response.once("end", cleanup);
        response.once("aborted", cleanup);
        response.once("error", cleanup);
    });
    request.once("error", cleanup);
    request.once("abort", cleanup);
    if (token.cancelled) cancel();
    else token.once("cancel", cancel);
}
function checkIsRangesSupported(response, reject) {`
  ]
])
await patch('DataSplitter', [
  [
    '            console.error(`Trailing ignored data: ${data.length} bytes`);\n            return;',
    '            callback(); // Multipart epilogues may arrive in a separate packet.\n            return;'
  ],
  [
    '    async handleData(chunk) {',
    `    _final(callback) {
        if (this.isFinished) { callback(); return; }
        // A response may end exactly at its final boundary. Completion must not
        // depend on receiving another TCP chunk after that boundary.
        const last = this.partIndexToLength.length - 1;
        if (this.partIndex !== last || this.remainingPartDataCount !== 0 ||
            this.actualPartLength !== this.partIndexToLength[last]) {
            callback(new Error("Incomplete multipart range response"));
            return;
        }
        this.copyExistingData(this.partIndexToTaskIndex.get(last) + 1, this.options.end)
            .then(() => {
                this.partIndex++;
                this.onPartEnd();
                this.finishHandler();
                callback();
            }).catch(callback);
    }
    async handleData(chunk) {`
  ],
  [
    `        const headerListEnd = chunk.indexOf(DOUBLE_CRLF, readOffset);`,
    `        const bufferedLength = this.headerListBuffer == null ? 0 : this.headerListBuffer.length;
        const headers = bufferedLength === 0 ? chunk.subarray(readOffset) :
            Buffer.concat([this.headerListBuffer, chunk.subarray(readOffset)]);
        const headerListEnd = headers.indexOf(DOUBLE_CRLF);`
  ],
  [
    '            return headerListEnd + DOUBLE_CRLF.length;',
    '            this.headerListBuffer = null;\n            return readOffset + headerListEnd + DOUBLE_CRLF.length - bufferedLength;'
  ]
])
await patch('DifferentialDownloader', [
  [
    '        const operations = (0, downloadPlanBuilder_1.computeOperations)(oldBlockMap, newBlockMap, logger);',
    `        const rawOperations = (0, downloadPlanBuilder_1.computeOperations)(oldBlockMap, newBlockMap, logger);
        const operations = this.options.isUseMultipleRangeRequest ? rawOperations : coalesceSingleRangeOperations(rawOperations, 64 * 1024);
        this.expectedOldFileSize = this.fileMetadataBuffer == null && Array.isArray(oldBlockMap.files)
            ? oldBlockMap.files.reduce((sum, file) => sum + file.sizes.reduce((s, n) => s + n, 0), 0)
            : null;`
  ],
  [
    `        const oldFileFd = await (0, fs_extra_1.open)(this.options.oldFile, "r");
        fdList.push({ descriptor: oldFileFd, path: this.options.oldFile });`,
    `        const oldFileFd = await (0, fs_extra_1.open)(this.options.oldFile, "r");
        fdList.push({ descriptor: oldFileFd, path: this.options.oldFile });
        if (this.expectedOldFileSize != null) {
            const oldSize = fs_1.fstatSync(oldFileFd).size;
            if (oldSize !== this.expectedOldFileSize) {
                const error = new Error(\`Old file size mismatch (\${oldSize} !== \${this.expectedOldFileSize})\`);
                error.code = "ERR_DIFFERENTIAL_BASELINE_MISMATCH";
                throw error;
            }
        }`
  ],
  [
    `            let downloadOperationCount = 0;
            let actualUrl = null;
            this.logger.info(\`Differential download: \${this.options.newUrl}\`);
            const requestOptions = this.createRequestOptions();
            requestOptions.redirect = "manual";
            w = (index) => {
                var _a, _b;
                if (index >= tasks.length) {
                    if (this.fileMetadataBuffer != null) {
                        firstStream.write(this.fileMetadataBuffer);
                    }
                    firstStream.end();
                    return;
                }
                const operation = tasks[index++];
                if (operation.kind === downloadPlanBuilder_1.OperationKind.COPY) {
                    // We are copying, let's not send status updates to the UI
                    if (downloadInfoTransform) {
                        downloadInfoTransform.beginFileCopy();
                    }
                    (0, DataSplitter_1.copyData)(operation, firstStream, oldFileFd, reject, () => w(index));
                    return;
                }
                const range = \`bytes=\${operation.start}-\${operation.end - 1}\`;
                requestOptions.headers.range = range;
                (_b = (_a = this.logger) === null || _a === void 0 ? void 0 : _a.debug) === null || _b === void 0 ? void 0 : _b.call(_a, \`download range: \${range}\`);
                // We are starting to download
                if (downloadInfoTransform) {
                    downloadInfoTransform.beginRangeDownload();
                }
                const request = this.httpExecutor.createRequest(requestOptions, response => {
                    response.on("error", reject);
                    response.on("aborted", () => {
                        reject(new Error("response has been aborted by the server"));
                    });
                    // Electron net handles redirects automatically, our NodeJS test server doesn't use redirects - so, we don't check 3xx codes.
                    if (response.statusCode >= 400) {
                        reject((0, builder_util_runtime_1.createHttpError)(response));
                    }
                    response.pipe(firstStream, {
                        end: false,
                    });
                    response.once("end", () => {
                        // Pass on that we are downloading a segment
                        if (downloadInfoTransform) {
                            downloadInfoTransform.endRangeDownload();
                        }
                        if (++downloadOperationCount === 100) {
                            downloadOperationCount = 0;
                            setTimeout(() => w(index), 1000);
                        }
                        else {
                            w(index);
                        }
                    });
                });
                request.on("redirect", (statusCode, method, redirectUrl) => {
                    this.logger.info(\`Redirect to \${removeQuery(redirectUrl)}\`);
                    actualUrl = redirectUrl;
                    (0, builder_util_runtime_1.configureRequestUrl)(new url_1.URL(actualUrl), requestOptions);
                    request.followRedirect();
                });
                this.httpExecutor.addErrorAndTimeoutHandlers(request, reject);
                request.end();
            };
            w(0);`,
    `            let downloadOperationCount = 0;
            let actualUrl = null;
            let settled = false;
            let activeRequest = null;
            let activeResponse = null;
            let pauseTimer = null;
            const abortActive = () => {
                if (pauseTimer != null) {
                    clearTimeout(pauseTimer);
                    pauseTimer = null;
                }
                const res = activeResponse;
                activeResponse = null;
                if (res != null) {
                    try { res.unpipe(firstStream); res.destroy(); } catch (_ignored) {}
                }
                const req = activeRequest;
                activeRequest = null;
                if (req != null) {
                    try { req.abort(); } catch (_ignored) {}
                }
            };
            const cleanup = () => {
                settled = true;
                this.options.cancellationToken.removeListener("cancel", onCancel);
                abortActive();
            };
            const fail = (error) => {
                if (settled) return;
                cleanup();
                reject(error);
            };
            const onCancel = () => fail(new builder_util_runtime_1.CancellationError());
            fileOut.once("close", cleanup);
            for (const stream of streams) {
                stream.once("error", cleanup);
            }
            if (this.options.cancellationToken.cancelled) {
                onCancel();
                return;
            }
            this.options.cancellationToken.once("cancel", onCancel);
            this.logger.info(\`Differential download: \${this.options.newUrl}\`);
            const requestOptions = this.createRequestOptions();
            requestOptions.redirect = "manual";
            w = (index) => {
                var _a, _b;
                if (settled) return;
                if (this.options.cancellationToken.cancelled) {
                    onCancel();
                    return;
                }
                if (index >= tasks.length) {
                    if (this.fileMetadataBuffer != null) {
                        firstStream.write(this.fileMetadataBuffer);
                    }
                    firstStream.end();
                    return;
                }
                const operation = tasks[index++];
                if (operation.kind === downloadPlanBuilder_1.OperationKind.COPY) {
                    // We are copying, let's not send status updates to the UI
                    if (downloadInfoTransform) {
                        downloadInfoTransform.beginFileCopy();
                    }
                    (0, DataSplitter_1.copyData)(operation, firstStream, oldFileFd, fail, () => w(index));
                    return;
                }
                const expectedLength = operation.end - operation.start;
                const range = \`bytes=\${operation.start}-\${operation.end - 1}\`;
                requestOptions.headers.range = range;
                (_b = (_a = this.logger) === null || _a === void 0 ? void 0 : _a.debug) === null || _b === void 0 ? void 0 : _b.call(_a, \`download range: \${range}\`);
                // We are starting to download
                if (downloadInfoTransform) {
                    downloadInfoTransform.beginRangeDownload();
                }
                const request = this.httpExecutor.createRequest(requestOptions, response => {
                    if (settled || this.options.cancellationToken.cancelled) {
                        try { response.destroy(); } catch (_ignored) {}
                        return;
                    }
                    activeResponse = response;
                    response.on("error", fail);
                    response.on("aborted", () => {
                        fail(new Error("response has been aborted by the server"));
                    });
                    // Electron net handles redirects automatically, our NodeJS test server doesn't use redirects - so, we don't check 3xx codes.
                    if (response.statusCode >= 400) {
                        fail((0, builder_util_runtime_1.createHttpError)(response));
                        return;
                    }
                    if (response.statusCode !== 206) {
                        fail(new Error(\`Server did not return partial content for range \${range} (status \${response.statusCode})\`));
                        return;
                    }
                    let receivedLength = 0;
                    response.on("data", (chunk) => {
                        receivedLength += chunk.length;
                        if (receivedLength > expectedLength) {
                            fail(new Error(\`Range \${range} exceeded expected length \${expectedLength}\`));
                        }
                    });
                    response.pipe(firstStream, {
                        end: false,
                    });
                    response.once("end", () => {
                        activeResponse = null;
                        activeRequest = null;
                        if (settled || this.options.cancellationToken.cancelled) return;
                        if (receivedLength !== expectedLength) {
                            fail(new Error(\`Range \${range} ended early (\${receivedLength}/\${expectedLength} bytes)\`));
                            return;
                        }
                        // Pass on that we are downloading a segment
                        if (downloadInfoTransform) {
                            downloadInfoTransform.endRangeDownload();
                        }
                        if (++downloadOperationCount === 100) {
                            downloadOperationCount = 0;
                            pauseTimer = setTimeout(() => {
                                pauseTimer = null;
                                w(index);
                            }, 1000);
                        }
                        else {
                            w(index);
                        }
                    });
                });
                activeRequest = request;
                request.on("redirect", (statusCode, method, redirectUrl) => {
                    if (settled) return;
                    this.logger.info(\`Redirect to \${removeQuery(redirectUrl)}\`);
                    actualUrl = redirectUrl;
                    (0, builder_util_runtime_1.configureRequestUrl)(new url_1.URL(actualUrl), requestOptions);
                    request.followRedirect();
                });
                this.httpExecutor.addErrorAndTimeoutHandlers(request, fail);
                request.end();
            };
            w(0);`
  ],
  [
    'exports.DifferentialDownloader = DifferentialDownloader;',
    `function coalesceSingleRangeOperations(operations, maxGap) {
    if (operations.length < 3) return operations;
    const merged = [];
    for (let i = 0; i < operations.length; i++) {
        const current = operations[i];
        const prev = merged.length > 0 ? merged[merged.length - 1] : null;
        if (current.kind === downloadPlanBuilder_1.OperationKind.COPY &&
            prev != null &&
            prev.kind === downloadPlanBuilder_1.OperationKind.DOWNLOAD) {
            let gap = 0;
            let j = i;
            while (j < operations.length && operations[j].kind === downloadPlanBuilder_1.OperationKind.COPY) {
                gap += operations[j].end - operations[j].start;
                if (gap > maxGap) break;
                j++;
            }
            if (gap <= maxGap &&
                j < operations.length &&
                operations[j].kind === downloadPlanBuilder_1.OperationKind.DOWNLOAD &&
                prev.end + gap === operations[j].start) {
                prev.end = operations[j].end;
                i = j;
                continue;
            }
        }
        if (current.kind === downloadPlanBuilder_1.OperationKind.DOWNLOAD &&
            prev != null &&
            prev.kind === downloadPlanBuilder_1.OperationKind.DOWNLOAD &&
            prev.end === current.start) {
            prev.end = current.end;
            continue;
        }
        merged.push({ ...current });
    }
    return merged;
}
exports.coalesceSingleRangeOperations = coalesceSingleRangeOperations;
exports.DifferentialDownloader = DifferentialDownloader;`
  ]
])
await patch('ProgressDifferentialDownloadCallbackTransform', [
  [
    `    endRangeDownload() {
        // _flush() will doour final 100%
        if (this.transferred !== this.progressDifferentialDownloadInfo.grandTotal) {
            this.onProgress({
                total: this.progressDifferentialDownloadInfo.grandTotal,
                delta: this.delta,
                transferred: this.transferred,
                percent: (this.transferred / this.progressDifferentialDownloadInfo.grandTotal) * 100,
                bytesPerSecond: Math.round(this.transferred / ((Date.now() - this.start) / 1000)),
            });
        }
    }`,
    `    endRangeDownload() {
        if (this.cancellationToken.cancelled) {
            return;
        }
        // _flush() will doour final 100%
        if (this.transferred !== this.progressDifferentialDownloadInfo.grandTotal) {
            this.onProgress({
                total: this.progressDifferentialDownloadInfo.grandTotal,
                delta: this.delta,
                transferred: this.transferred,
                percent: (this.transferred / this.progressDifferentialDownloadInfo.grandTotal) * 100,
                bytesPerSecond: Math.round(this.transferred / ((Date.now() - this.start) / 1000)),
            });
            this.delta = 0;
        }
    }`
  ]
])
await patchFile('out/AppUpdater.js', [
  [
    `        catch (e) {
            this._logger.error(\`Cannot download differentially, fallback to full download: \${e.stack || e}\`);
            if (this._testOnlyOptions != null) {`,
    `        catch (e) {
            this._logger.error(\`Cannot download differentially, fallback to full download: \${e.stack || e}\`);
            if (e != null && e.code === "ERR_DIFFERENTIAL_BASELINE_MISMATCH") {
                throw e;
            }
            if (this._testOnlyOptions != null) {`
  ]
])
console.log(
  'Patched electron-updater: coalesced single-range, cancellation/status guards, multipart EOF/headers and baseline check'
)
