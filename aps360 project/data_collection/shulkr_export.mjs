import { readFile, writeFile, rename } from 'node:fs/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { gunzipSync } from 'node:zlib';
import { setTimeout } from 'node:timers/promises';

const job = JSON.parse(await readFile(process.argv[2], 'utf8'));
const input = new Uint8Array(await readFile(job.input));
const codec = await import(pathToFileURL(path.join(job.runtime, job.nbt)).href);
const build = codec.r(input);
const dims = codec.n(build.bounds);
if (job.expectedDimensions && ['x', 'y', 'z'].some(axis => dims[axis] !== job.expectedDimensions[axis])) {
  throw new Error(`Native build dimensions disagree with the catalog: ${JSON.stringify(dims)}`);
}
if (job.expectedBlocks != null && build.entries.length !== job.expectedBlocks) {
  throw new Error(`Native build has ${build.entries.length} entries, catalog declares ${job.expectedBlocks}`);
}

let response;
globalThis.self = { postMessage(message) { response = message; } };
const networkFetch = globalThis.fetch;
globalThis.fetch = async (url, options) => String(url).startsWith('file:')
  ? new Response(await readFile(fileURLToPath(url)))
  : networkFetch(url, options);
await import(pathToFileURL(path.join(job.runtime, job.worker)).href);
await self.onmessage({ data: { buildUrl: pathToFileURL(job.input).href, format: job.format, meta: job.meta } });
if (!response?.ok) throw new Error(response?.error ?? 'Converter returned no result');
const bytes = Buffer.from(response.bytes);
const uncompressed = job.format === 'schem' ? gunzipSync(bytes) : bytes;
const exported = codec.t.parseUncompressed(uncompressed, job.format === 'schem' ? 'big' : 'little');
const simplified = codec.t.simplify(exported);
const resultDims = job.format === 'schem'
  ? { x: simplified.Schematic.Width, y: simplified.Schematic.Height, z: simplified.Schematic.Length }
  : { x: simplified.size[0], y: simplified.size[1], z: simplified.size[2] };
if (['x', 'y', 'z'].some(axis => dims[axis] !== resultDims[axis])) {
  throw new Error(`Export dimensions disagree with the source: ${JSON.stringify(resultDims)}`);
}
await writeFile(job.output + '.part', bytes);
for (let attempt = 0; ; attempt++) {
  try {
    await rename(job.output + '.part', job.output);
    break;
  } catch (error) {
    if (!['EACCES', 'EPERM', 'EBUSY'].includes(error.code) || attempt === 5) throw error;
    await setTimeout(100 * 2 ** attempt);
  }
}
process.stdout.write(JSON.stringify({ bytes: bytes.length, sha256: createHash('sha256').update(bytes).digest('hex'),
  dimensions: dims, blocks: build.entries.length, validated: true }));
