const missingUrl = __MISSING_URL__;
const readUrl = __READ_URL__;
const firstUploadUrl = __FIRST_UPLOAD_URL__;
const secondUploadUrl = __SECOND_UPLOAD_URL__;
const completionUploadUrl = __COMPLETION_UPLOAD_URL__;

async function verifyLocalPageModules() {
  for (let attempt = 0; attempt < 100; ++attempt) {
    if (window.__nexusModuleSmoke === 'module-chunk-ok') return;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  throw new Error('local page module chunk failed');
}

async function verifyMissingResource() {
  const response = await fetch(missingUrl);
  if (response.status !== 404) throw new Error('missing resource accepted');
}

async function verifyLocalPageRange() {
  const full = new Uint8Array(await (await fetch('./resource_smoke.css')).arrayBuffer());
  const cases = [
    ['bytes=2-9', 2, 10], ['bytes=0-9', 0, 10],
    ['bytes=2-', 2, full.length], ['bytes=-8', full.length - 8, full.length],
    [`bytes=2-${full.length + 99}`, 2, full.length],
    [`bytes=-${full.length + 99}`, 0, full.length],
  ];
  for (const [range, start, end] of cases) {
    for (const method of ['GET', 'HEAD']) {
      const response = await fetch('./resource_smoke.css', {method, headers: {Range: range}});
      const part = new Uint8Array(await response.arrayBuffer());
      const expected = method === 'HEAD' ? new Uint8Array() : full.slice(start, end);
      if (response.status !== 206 || part.length !== expected.length ||
          Number(response.headers.get('content-length')) !== end - start ||
          response.headers.get('content-range') !== `bytes ${start}-${end - 1}/${full.length}` ||
          !part.every((value, index) => value === expected[index])) {
        throw new Error('local page range failed');
      }
    }
  }
  await verifyRejectedLocalPageRanges(full.length);
}

async function verifyRejectedLocalPageRanges(size) {
  for (const range of [`bytes=${size}-`, 'bytes=9-2', 'bytes=0-1,4-5']) {
    const response = await fetch('./resource_smoke.css', {headers: {Range: range}});
    if (response.status !== 416 || (await response.arrayBuffer()).byteLength !== 0 ||
        response.headers.get('content-range') !== `bytes */${size}`) {
      throw new Error('invalid local page range accepted');
    }
  }
}

async function cancelResourceRead() {
  const response = await fetch(readUrl);
  if (!response.ok || !response.body) throw new Error('cancel preflight failed');
  const reader = response.body.getReader();
  await reader.read();
  await reader.cancel();
}

async function verifyRepeatedReads() {
  for (let index = 0; index < 6; ++index) {
    const response = await fetch(readUrl);
    const text = await response.text();
    if (!response.ok || !text.startsWith('NEXUS_RESOURCE_SMOKE\n')) {
      throw new Error('resource read failed');
    }
  }
}

async function uploadResource(url, payload, message) {
  const response = await fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/octet-stream'},
    body: payload,
  });
  if (!response.ok || !(await response.json()).ok) throw new Error(message);
}

void (async () => {
  try {
    await verifyLocalPageModules();
    await verifyLocalPageRange();
    await verifyMissingResource();
    await cancelResourceRead();
    await verifyRepeatedReads();
    const firstUpload = new TextEncoder().encode('NEXUS_UPLOAD_ONE');
    await uploadResource(firstUploadUrl, firstUpload, 'upload failed');
    const replay = await fetch(firstUploadUrl, {
      method: 'POST',
      headers: {'Content-Type': 'application/octet-stream'},
      body: firstUpload,
    });
    if (replay.status !== 404) throw new Error('upload replay accepted');
    const secondUpload = new TextEncoder().encode('NEXUS_UPLOAD_TWO');
    await uploadResource(secondUploadUrl, secondUpload, 'marker upload failed');
    const completionUpload = new TextEncoder().encode('NEXUS_UPLOAD_COMPLETE');
    await fetch(completionUploadUrl, {
      method: 'POST',
      headers: {'Content-Type': 'application/octet-stream'},
      body: completionUpload,
    });
    document.title = 'NEXUS_RESOURCE_SMOKE_OK';
  } catch (error) {
    document.title = 'NEXUS_RESOURCE_SMOKE_FAILED';
  }
})();
