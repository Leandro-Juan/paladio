import 'server-only';
import crypto from 'node:crypto';
import zlib from 'node:zlib';

const MIMETYPE_STR = 'application/vnd.paladio.trip+zip';
const MAX_ARCHIVE_BYTES = 50 * 1024 * 1024; // 50 MB compressed upload cap
const MAX_UNCOMPRESSED_ENTRY_BYTES = 25 * 1024 * 1024; // 25 MB per file cap
const MAX_TOTAL_UNCOMPRESSED_BYTES = 80 * 1024 * 1024; // 80 MB total extracted cap

export interface UnpackedDemoTripPackage {
  manifest: Record<string, unknown>;
  itinerary: Record<string, unknown>;
  wallet: Record<string, unknown>;
  expenses: Record<string, unknown>;
  collections: Record<string, unknown>;
}

interface ZipEntry {
  filename: string;
  compressionMethod: number;
  compressedSize: number;
  uncompressedSize: number;
  localHeaderOffset: number;
}

function isSafeArchivePath(entryName: string): boolean {
  if (!entryName || entryName.includes('\0') || entryName.startsWith('/') || entryName.startsWith('\\')) {
    return false;
  }
  const normalized = entryName.replace(/\\/g, '/');
  if (/^[a-zA-Z]:/.test(normalized)) {
    return false;
  }
  const parts = normalized.split('/');
  return !parts.some((p) => p === '..');
}

function findEocdOffset(buf: Buffer): number {
  const minEocdSize = 22;
  const maxCommentLength = 65535;
  const searchStart = Math.max(0, buf.length - minEocdSize - maxCommentLength);

  for (let i = buf.length - minEocdSize; i >= searchStart; i -= 1) {
    if (
      buf[i] === 0x50 &&
      buf[i + 1] === 0x4b &&
      buf[i + 2] === 0x05 &&
      buf[i + 3] === 0x06
    ) {
      return i;
    }
  }
  return -1;
}

function readZipEntries(buf: Buffer): { entries: ZipEntry[]; entryMap: Map<string, ZipEntry> } {
  if (buf.length > MAX_ARCHIVE_BYTES) {
    throw new Error('Archive exceeds maximum allowed size (50 MB).');
  }
  const eocdOffset = findEocdOffset(buf);
  if (eocdOffset === -1) {
    throw new Error('Invalid .trip archive: not a valid ZIP file.');
  }

  const totalEntries = buf.readUInt16LE(eocdOffset + 10);
  const centralDirOffset = buf.readUInt32LE(eocdOffset + 16);
  const entries: ZipEntry[] = [];
  const entryMap = new Map<string, ZipEntry>();

  let offset = centralDirOffset;
  for (let i = 0; i < totalEntries; i += 1) {
    if (offset + 46 > buf.length) {
      throw new Error('Corrupt .trip archive: truncated central directory.');
    }
    const sig = buf.readUInt32LE(offset);
    if (sig !== 0x02014b50) {
      throw new Error('Corrupt .trip archive: invalid central directory signature.');
    }
    const compressionMethod = buf.readUInt16LE(offset + 10);
    const compressedSize = buf.readUInt32LE(offset + 20);
    const uncompressedSize = buf.readUInt32LE(offset + 24);
    const filenameLen = buf.readUInt16LE(offset + 28);
    const extraLen = buf.readUInt16LE(offset + 30);
    const commentLen = buf.readUInt16LE(offset + 32);
    const localHeaderOffset = buf.readUInt32LE(offset + 42);

    const filenameStart = offset + 46;
    const filenameEnd = filenameStart + filenameLen;
    if (filenameEnd > buf.length) {
      throw new Error('Corrupt .trip archive: truncated entry filename.');
    }
    const filename = buf.toString('utf8', filenameStart, filenameEnd);
    if (!isSafeArchivePath(filename)) {
      throw new Error(`Invalid archive member path: ${filename}`);
    }

    const entry: ZipEntry = {
      filename,
      compressionMethod,
      compressedSize,
      uncompressedSize,
      localHeaderOffset,
    };
    entries.push(entry);
    entryMap.set(filename, entry);

    offset = filenameEnd + extraLen + commentLen;
  }

  return { entries, entryMap };
}

function extractEntryBytes(buf: Buffer, entry: ZipEntry): Buffer {
  const local = entry.localHeaderOffset;
  if (local + 30 > buf.length || buf.readUInt32LE(local) !== 0x04034b50) {
    throw new Error(`Corrupt .trip archive: invalid local header for ${entry.filename}.`);
  }
  if (entry.uncompressedSize > MAX_UNCOMPRESSED_ENTRY_BYTES) {
    throw new Error(`Archive entry exceeds maximum allowed size: ${entry.filename}.`);
  }

  const filenameLen = buf.readUInt16LE(local + 26);
  const extraLen = buf.readUInt16LE(local + 28);
  const dataStart = local + 30 + filenameLen + extraLen;
  const dataEnd = dataStart + entry.compressedSize;
  if (dataEnd > buf.length) {
    throw new Error(`Corrupt .trip archive: truncated data for ${entry.filename}.`);
  }

  const rawSlice = buf.subarray(dataStart, dataEnd);
  if (entry.compressionMethod === 0) {
    return Buffer.from(rawSlice);
  }
  if (entry.compressionMethod === 8) {
    const inflated = zlib.inflateRawSync(rawSlice, {
      maxOutputLength: MAX_UNCOMPRESSED_ENTRY_BYTES,
    });
    return inflated;
  }
  throw new Error(
    `Unsupported compression method (${entry.compressionMethod}) for ${entry.filename}.`
  );
}

function parseJsonObject(buf: Buffer, entry: ZipEntry): Record<string, unknown> {
  const content = extractEntryBytes(buf, entry);
  try {
    const parsed = JSON.parse(content.toString('utf8'));
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('Expected a JSON object');
    }
    return parsed as Record<string, unknown>;
  } catch (err) {
    throw new Error(
      `Invalid JSON in ${entry.filename}: ${err instanceof Error ? err.message : String(err)}`
    );
  }
}

export function unpackDemoTripPackage(archiveBuffer: Buffer): UnpackedDemoTripPackage {
  const { entries, entryMap } = readZipEntries(archiveBuffer);

  if (entries.length === 0 || entries[0].filename !== 'mimetype') {
    throw new Error("Invalid .trip archive: 'mimetype' must be the first entry in the archive.");
  }

  const mimetypeEntry = entries[0];
  if (mimetypeEntry.compressionMethod !== 0) {
    throw new Error("Invalid .trip archive: 'mimetype' entry must be stored uncompressed.");
  }
  const mimetypeValue = extractEntryBytes(archiveBuffer, mimetypeEntry).toString('ascii').trim();
  if (mimetypeValue !== MIMETYPE_STR) {
    throw new Error(
      `Invalid .trip archive: Unexpected MIME type '${mimetypeValue}', expected '${MIMETYPE_STR}'.`
    );
  }

  const totalDeclared = entries.reduce((sum, e) => sum + e.uncompressedSize, 0);
  if (totalDeclared > MAX_TOTAL_UNCOMPRESSED_BYTES) {
    throw new Error('Archive uncompressed size exceeds maximum allowed limit.');
  }

  const manifestEntry = entryMap.get('paladio.json');
  if (!manifestEntry) {
    throw new Error('Missing required paladio.json manifest in package root.');
  }
  const manifest = parseJsonObject(archiveBuffer, manifestEntry);

  const fileManifest = manifest.file_manifest;
  if (fileManifest && typeof fileManifest === 'object' && !Array.isArray(fileManifest)) {
    const mismatches: string[] = [];
    for (const [filename, metaRaw] of Object.entries(fileManifest as Record<string, unknown>)) {
      const targetEntry = entryMap.get(filename);
      if (!targetEntry) {
        mismatches.push(`Missing file in archive: ${filename}`);
        continue;
      }
      const meta = (metaRaw || {}) as Record<string, unknown>;
      if (typeof meta.sha256 === 'string' && meta.sha256.length > 0) {
        const bytes = extractEntryBytes(archiveBuffer, targetEntry);
        const computed = crypto.createHash('sha256').update(bytes).digest('hex');
        if (computed !== meta.sha256) {
          mismatches.push(`Checksum mismatch for ${filename}`);
        }
      }
    }
    if (mismatches.length > 0) {
      throw new Error(`Package integrity failure: ${mismatches.join('; ')}`);
    }
  }

  const requiredFiles = ['itinerary.json', 'wallet.json', 'expenses.json', 'collections.json'] as const;
  for (const name of requiredFiles) {
    if (!entryMap.has(name)) {
      throw new Error(`Invalid .trip archive: missing required ${name}.`);
    }
  }

  return {
    manifest,
    itinerary: parseJsonObject(archiveBuffer, entryMap.get('itinerary.json')!),
    wallet: parseJsonObject(archiveBuffer, entryMap.get('wallet.json')!),
    expenses: parseJsonObject(archiveBuffer, entryMap.get('expenses.json')!),
    collections: parseJsonObject(archiveBuffer, entryMap.get('collections.json')!),
  };
}
