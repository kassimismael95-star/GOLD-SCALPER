
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import {
  mkdir,
  readFile,
  readdir,
  rm,
  stat,
  writeFile
} from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(
  dirname(fileURLToPath(import.meta.url)),
  '..'
);

const source = join(
  root,
  'public',
  'download',
  'GoldScalperAI.apk'
);

const distDownload = join(root, 'dist', 'download');
const partsDir = join(distDownload, 'parts');

const CHUNK_BYTES = 20 * 1024 * 1024;

async function sha256File(path) {
  const hash = createHash('sha256');

  for await (const chunk of createReadStream(path)) {
    hash.update(chunk);
  }

  return hash.digest('hex');
}

async function main() {
  const sourceInfo = await stat(source).catch(() => null);

  if (!sourceInfo?.isFile() || sourceInfo.size <= 0) {
    throw new Error(
      `Required APK source is missing or empty: ${source}`
    );
  }

  await mkdir(partsDir, { recursive: true });

  // Remove stale generated parts before packaging.
  for (const name of await readdir(partsDir)) {
    await rm(join(partsDir, name), {
      force: true,
      recursive: true
    });
  }

  const apk = await readFile(source);
  const chunks = [];

  const fullHash = createHash('sha256');
  fullHash.update(apk);

  for (
    let offset = 0, index = 0;
    offset < apk.length;
    offset += CHUNK_BYTES, index += 1
  ) {
    const part = apk.subarray(
      offset,
      Math.min(offset + CHUNK_BYTES, apk.length)
    );

    const file = `chunk-${String(index).padStart(4, '0')}.bin`;

    if (part.length >= 25 * 1024 * 1024) {
      throw new Error(
        `Generated part exceeds Cloudflare asset limit: ${file}`
      );
    }

    await writeFile(join(partsDir, file), part);

    chunks.push({
      file,
      bytes: part.length,
      sha256: createHash('sha256')
        .update(part)
        .digest('hex')
    });
  }

  const manifest = {
    format: 'gold-scalper-apk-parts-v1',
    fileName: 'GoldScalperAI.apk',
    totalBytes: apk.length,
    sha256: fullHash.digest('hex'),
    chunkBytes: CHUNK_BYTES,
    chunks
  };

  await writeFile(
    join(distDownload, 'apk-manifest.json'),
    `${JSON.stringify(manifest, null, 2)}\n`
  );

  // Remove only the oversized generated copy.
  // The original APK remains in GitHub.
  await rm(
    join(distDownload, 'GoldScalperAI.apk'),
    { force: true }
  );

  const maxPart = Math.max(
    ...chunks.map((chunk) => chunk.bytes)
  );

  console.log(
    `Packaged ${apk.length} APK bytes into ${chunks.length} Cloudflare-safe assets (largest part: ${maxPart} bytes).`
  );
}

main().catch((error) => {
  console.error('APK asset packaging failed:', error);
  process.exitCode = 1;
});
