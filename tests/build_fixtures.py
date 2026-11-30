#!/usr/bin/env python3
"""Build the test site: books, documents, comics and a fake TTS voice, under tests/site/ (git-ignored).

    python3 tests/build_fixtures.py

The reader itself is linked in as tests/site/reader/index.html (with libs/, fonts/, kokoro/ and pocket/ if
they have been fetched next to it). Pure standard library: zipfile, struct, zlib.
"""
import base64
import random
import io
import json
import math
import os
import shutil
import struct
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SITE = HERE / "site"
REMOTE = "http://localhost:8792"  # the "other site" the hostile book points at (see server.py --log)
BLOCKED = "http://blocked.example"  # a site the test browser blocks: any request to it shows up in page.blocked


def png(w, h, rgb):
    """A plain one-colour PNG."""
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


# A stand-in for ZONOS3's browser engine (zonos/engine/engine.js): the same exports, no WebGPU. It records what it was
# asked in window.zonosFake; window.zonosFakeFail makes init fail; text with FAILME is refused (400).
ZONOS_FAKE = r"""
const wait = ms => new Promise(r => setTimeout(r, ms));
// Like the real engine: init starts up once (later calls resolve at once; a failed one can be retried), every
// onFatal callback is called, and nothing it was doing is ended then. window.zonosFakeCutAt = n ends the nth
// request's stream early as if finished (as the engine does after an error once audio has started); window.zonosFakeHang
// makes streams wait for good (until aborted).
let started = null;
const fatal = [], encoder = [], made = new Map();
window.zonosFatal = msg => { for (const cb of fatal) cb(msg); };
export const engine = {
  init(progress, opts) {
    return started ??= (async () => {
      window.zonosFake = { base: opts.base, cache: opts.cache, requests: [], inits: (window.zonosFake?.inits || 0) + 1, cut: 0 };
      // Downloaded the first time, then read from Cache Storage (as the engine keeps them there), unless the test says
      // the browser didn't keep it (window.zonosFakeNoKeep) or dropped it (window.zonosFakeDropped).
      const cache = await caches.open('zonos3-web-models-v6');
      if (window.zonosFakeDropped) for (const k of await cache.keys()) await cache.delete(k);
      const fromCache = (await cache.keys()).length > 0;
      for (let i = 1; i <= 4; i++) { progress({ models: ['backbone', 'zac'], loaded: i * 245e6, total: 980e6, fetched: fromCache ? 0 : i * 245e6 }); await wait(30); }
      if (window.zonosFakeFail) throw new Error(window.zonosFakeFail);
      // All 16 model files kept, or (window.zonosFakeNoKeep: out of room) only the first 3, as Chrome does when
      // a save runs into the site's quota.
      if (!fromCache) for (let i = 0; i < (window.zonosFakeNoKeep ? 3 : 16); i++) await cache.put(opts.base + `shard-${i}.bin`, new Response('x'));
    })().catch(e => { started = null; throw e; });
  },
  onFatal(cb) { fatal.push(cb); window.zonosFatals = fatal.length; },
  onEncoderProgress(cb) { encoder.push(cb); },
};
const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { 'content-type': 'application/json' } });
export async function localFetch(path, init = {}) {
  if (path === '/v2/speakers' && (init.method || 'GET') === 'GET') return json({ speakers: [
    { id: 'default_gaspard', label: 'Gaspard fr M 1', original_name: 'Gaspard_fr_M_1.mp3', is_default: true },
    { id: 'default_savannah', label: 'Savannah en American F 1', original_name: 'Savannah_en-American_F_1.mp3', is_default: true },
    { id: 'default_willow', label: 'Willow en asrm F 1', original_name: 'Willow_en-asrm_F_1.wav', is_default: true },
    { id: 'session_voice', label: 'x', original_name: null, is_default: false }] });
  // Custom voices (E-48): a clip cached in a session (the engine wants the header), and its embedding, made with
  // the speaker encoder (downloaded the first time). A clip starting "NOTAUDIO" can't be decoded.
  const session = new Headers(init.headers).get('x-tts-session-id');
  if (path === '/v2/speakers' && init.method === 'POST' && window.zonosFakeSlowSpeakers) await wait(window.zonosFakeSlowSpeakers);
  if (path === '/v2/speakers' && init.method === 'POST' && window.zonosFakeHangSpeakers) {
    window.zonosFake.speakerHangs = (window.zonosFake.speakerHangs || 0) + 1;
    return new Promise((_, rej) => init.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError'))));
  }
  if (path === '/v2/speakers' && init.method === 'POST') {
    if (!session) return json({ detail: 'X-TTS-Session-ID header is required' }, 400);
    const body = JSON.parse(init.body), clip = atob(body.speaker_audio_base64 || '');
    window.zonosFake.speakers = (window.zonosFake.speakers || 0) + 1;
    if (!clip.length || clip.startsWith('NOTAUDIO')) return json({ detail: 'Provide an audio file to cache as the speaker reference.' }, 400);
    const id = 'spk_' + made.size;
    let sum = 0; for (let i = 0; i < clip.length; i++) sum = (sum * 31 + clip.charCodeAt(i)) % 9973;
    made.set(id, sum);
    return json({ id, label: body.label });
  }
  const m = /^\/v2\/speakers\/([^/]+)\/embedding$/.exec(path);
  if (m) {
    if (!made.has(m[1])) return json({ detail: 'unknown voice' }, 400);
    for (const cb of encoder) cb({ models: ['spk'], loaded: 45e6, total: 45e6, fetched: window.zonosFake.encoded ? 0 : 45e6 });
    window.zonosFake.encoded = (window.zonosFake.encoded || 0) + 1;
    return json({ id: m[1], embedding: Array.from({ length: 192 }, (_, i) => ((made.get(m[1]) + i) % 97) / 97) });
  }
  if (path !== '/v2/generate') return json({ detail: 'Not Found' }, 404);
  const body = JSON.parse(init.body);
  // (An embedding file: its NPY header checked, and its first value kept, to tell voices apart.)
  if (body.speaker_embedding_base64) {
    const npy = Uint8Array.from(atob(body.speaker_embedding_base64), c => c.charCodeAt(0));
    const hlen = npy[8] | npy[9] << 8, header = String.fromCharCode(...npy.slice(10, 10 + hlen));
    if (String.fromCharCode(...npy.slice(1, 6)) !== 'NUMPY' || !/'descr': '<f4'/.test(header) || !/\(192,\)/.test(header) || (10 + hlen) % 64)
      return json({ detail: 'bad embedding file' }, 400);
    body.embedding0 = new Float32Array(npy.buffer.slice(10 + hlen, 14 + hlen))[0];
    delete body.speaker_embedding_base64;
  }
  window.zonosFake.requests.push(body);
  if (body.text.includes('FAILME')) return json({ detail: 'Unknown cached speaker id' }, 400);
  const n = Math.round(44100 * (0.3 * body.text.split(/\s+/).length + 0.3));
  const f = new Float32Array(n);
  for (let i = 0; i < n; i++) f[i] = 0.1 * Math.sin(i * 0.05);
  const bytes = new Uint8Array(f.buffer), signal = init.signal;
  const cut = window.zonosFakeCutAt === window.zonosFake.requests.length;
  if (cut) window.zonosFake.cut++;
  return new Response(new ReadableStream({ async start(c) {
    if (window.zonosFakeHang) { signal?.addEventListener('abort', () => c.error(new DOMException('aborted', 'AbortError'))); return; }
    // (Chunks of 8,821 bytes: samples split across them, as the real engine's may be.)
    for (let i = 0; i < (cut ? 8821 : bytes.length); i += 8821) {
      if (signal?.aborted) { window.zonosFake.aborted = (window.zonosFake.aborted || 0) + 1; c.error(new DOMException('aborted', 'AbortError')); return; }
      c.enqueue(bytes.slice(i, i + 8821)); await wait(10);
    }
    c.close();
  } }), { headers: { 'x-audio-sample-rate': '44100' } });
}
"""


# A stand-in for Reverb's browser engine (reverb/engine/reverb.js): the same exports the reader uses, no WebGPU. It
# records what it was asked in window.reverbFake; window.reverbFakeFail makes loading fail; window.reverbLose(msg)
# loses the GPU; text with FAILME is refused. Verbalizer spells out digits, as Verbalis would.
REVERB_FAKE = r"""
const wait = ms => new Promise(r => setTimeout(r, ms));
const WORDS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'];
export class Verbalizer {
  constructor(lang) { if (!['de', 'en', 'es', 'fr', 'it', 'pl', 'pt'].includes(lang)) throw new Error('no ' + lang); this.lang = lang; }
  process(text) { return text.replace(/\d/g, d => (this.lang === 'en' ? WORDS[d] : this.lang + d)); }
}
export const tgpu = { async init(opts) {
  let lose;
  const lost = new Promise(r => { lose = r; });
  window.reverbLose = message => lose({ message });
  (window.reverbFake ??= { requests: [] }).gpuOpts = opts;
  return { device: { lost } };
} };
export function initRunntime(root) { window.reverbFake.runntime = !!root; }
// (Decoded by the browser, resampled to the rate asked for, mono.)
export async function decodeAudio(data, sampleRate = 16000) {
  const buf = await new OfflineAudioContext(1, 1, sampleRate).decodeAudioData(data);
  return buf.getChannelData(0);
}
// The voice maker: window.reverbFakeMakerFail makes fromRecording fail; window.reverbFakeMakeSlow delays it.
export async function createVoiceMaker(config, { cache } = {}) {
  const f = window.reverbFake;
  f.makers = (f.makers || 0) + 1;
  f.makerCodec = config.codecPath; f.makerCache = cache?.name;
  return { minSeconds: 3, maxSeconds: 30, async fromRecording(samples, o) {   // (runntime's 3 s: T-67)
    f.made = [...(f.made || []), { seconds: Math.round(samples.length / o.sampleRate * 10) / 10, rate: o.sampleRate, transcript: o.transcript, language: o.language }];
    await wait(window.reverbFakeMakeSlow || 20);
    if (window.reverbFakeMakerFail) throw Object.assign(new Error(window.reverbFakeMakerFail), { code: 'INVALID_ARGUMENT' });
    return { codes: new Int32Array(8 * 3).fill(7), frames: 3, transcript: o.transcript, language: o.language, speechFrames: 3 };
  } };
}
// The cache in the site's private file system, as runntime's (one folder per name; window.reverbFakeNoOpfs: none).
export async function createOpfsCache(name) {
  (window.reverbFake ??= { requests: [] }).cacheName = name;
  if (window.reverbFakeNoOpfs) return undefined;
  const dir = await (await navigator.storage.getDirectory()).getDirectoryHandle(name, { create: true });
  return { name, dir };
}
const fileName = k => k.replace(/[^a-zA-Z0-9._-]/g, '_');
const partName = p => fileName(`st/reverb-v1/${p.replace(/^https?:\/\//, '')}/0-8388608`);
export async function createTextToSpeech(opts, { cache, onBytes } = {}) {
  const f = window.reverbFake;
  f.loads = (f.loads || 0) + 1;
  f.opts = { modelPath: opts.modelPath, codecPath: opts.codecPath, tokenizerPath: opts.tokenizerPath, dtype: opts.dtype ?? null, verbalize: !!opts.verbalize };
  f.cache = cache?.name;
  // (Downloaded, with progress, only what the cache doesn't have; kept unless window.reverbFakeNoKeep.)
  let missing = !cache;
  for (const p of [opts.modelPath, opts.codecPath]) {
    if (!cache) break;
    try { await cache.dir.getFileHandle(partName(p)); } catch {
      missing = true;
      if (!window.reverbFakeNoKeep) { const w = await (await cache.dir.getFileHandle(partName(p), { create: true })).createWritable(); await w.write('x'); await w.close(); }
    }
  }
  if (missing) for (let i = 0, n = window.reverbFakeSteps || 4; i < n; i++) { onBytes?.(Math.round(200 / n) * 1048576); await wait(20); }
  if (window.reverbFakeLoseDuringLoad) window.reverbLose('lost while loading');
  if (window.reverbFakeFail) throw new Error(window.reverbFakeFail);
  return {
    sampleRate: 24000,
    async synthesize(text, input, o = {}) {
      if (!(input.codes instanceof Int32Array)) throw new Error('codes must be an Int32Array');
      // (As runntime's spokenInput: with verbalize, the text and the voice's words spelled in the voice's language,
      // and the voice rebuilt without its speechFrames: round 40 review, M-214.)
      const voice = opts.verbalize ? { codes: input.codes, frames: input.frames, language: input.language, transcript: opts.verbalize(input.transcript, input.language) } : input;
      const spoken = opts.verbalize ? opts.verbalize(text, input.language) : text;
      f.requests.push({ text, spoken, language: voice.language, transcript: voice.transcript, frames: voice.frames, speechFrames: voice.speechFrames, seed: o.seed });
      if (text.includes('FAILME')) throw Object.assign(new Error('the text needs 900 frames, more than the 800 this device runs at once'), { code: 'INVALID_ARGUMENT' });
      await wait(window.reverbFakeSlow || 30);
      const n = Math.round(24000 * (0.3 * text.split(/\s+/).length + 0.2)), out = new Float32Array(n);
      for (let i = 0; i < n; i++) out[i] = 0.1 * Math.sin(i * 0.05);
      return out;
    }
  };
}
"""


def xhtml(title, body, head="", lang="en"):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}">
<head><title>{title}</title>{head}</head><body>{body}</body></html>"""


def epub(path, title, chapters, uid="urn:uuid:test", extra=None, lang="en"):
    """chapters: [(file name, title, xhtml body, extra head)]; extra: {zip path: bytes}."""
    items = "".join(f'<item id="c{i}" href="{f}" media-type="application/xhtml+xml"/>' for i, (f, *_r) in enumerate(chapters))
    for name in (extra or {}):
        if name.startswith("OEBPS/"):
            mt = {".png": "image/png", ".css": "text/css", ".wav": "audio/wav", ".smil": "application/smil+xml"}.get(os.path.splitext(name)[1], "application/octet-stream")
            items += f'<item id="x{abs(hash(name))}" href="{name[6:]}" media-type="{mt}"/>'
    spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
    nav_items = "".join(f'<li><a href="{f}">{t}</a></li>' for f, t, *_r in chapters)
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"{' unique-identifier="uid"' if uid else ''}>
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{f'<dc:identifier id="uid">{uid}</dc:identifier>' if uid else ''}
<dc:title>{title}</dc:title><dc:creator>Test Author</dc:creator><dc:language>{lang}</dc:language></metadata>
<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>{items}</manifest>
<spine>{spine}</spine></package>"""
    nav = xhtml("Contents", f'<nav epub:type="toc"><ol>{nav_items}</ol></nav>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:   # compressed, like real EPUBs (mimetype stays stored)
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml", """<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""")
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/nav.xhtml", nav)
        for f, t, body, *head in chapters:
            z.writestr(f"OEBPS/{f}", xhtml(t, body, head[0] if head else "", head[1] if len(head) > 1 else lang))   # (a chapter's own language: L-433)
        for name, data in (extra or {}).items():
            z.writestr(zipfile.ZipInfo(name) if data == b"" else name, data)   # empty files stored (0 bytes), as tools do


def epub_items(path, title, items, spine, files, uid, nav=None):
    """An EPUB with a hand-written manifest: items [(id, href, media-type, extra attributes)], spine [id],
    files {path under OEBPS/: bytes or text}."""
    manifest = "".join(f'<item id="{i}" href="{h}" media-type="{t}" {x}/>' for i, h, t, x in items)
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">{uid}</dc:identifier>
<dc:title>{title}</dc:title><dc:language>en</dc:language></metadata>
<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>{manifest}</manifest>
<spine>{"".join(f'<itemref idref="{i}"/>' for i in spine)}</spine></package>"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml", """<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""")
        z.writestr("OEBPS/content.opf", opf)
        links = "".join(f'<li><a href="{h}">{t}</a></li>' for h, t in (nav or [("nav.xhtml", "Contents")]))
        z.writestr("OEBPS/nav.xhtml", xhtml("Contents", f'<nav epub:type="toc"><ol>{links}</ol></nav>'))
        for name, data in files.items():
            z.writestr("OEBPS/" + name, data)


def raw_zip(path, entries, comment=b""):
    """Write a ZIP byte by byte, for archives zipfile won't make on purpose. entries: dicts with name (bytes),
    data, and optionally deflate (bool), method (override), flags, cextra / lextra (central / local extra
    fields), usize (a declared size that isn't true) and crc (a wrong checksum)."""
    out, central = bytearray(), bytearray()
    for e in entries:
        data, name = e["data"], e["name"]
        if e.get("deflate"):
            c = zlib.compressobj(9, zlib.DEFLATED, -15); comp = c.compress(data) + c.flush()
        else:
            comp = data
        comp += e.get("junk", b"")   # bytes after the compressed data (some tools leave them)
        method = e.get("method", 8 if e.get("deflate") else 0)
        crc, flags = e.get("crc", zlib.crc32(data) & 0xFFFFFFFF), e.get("flags", 0)
        usize = e.get("usize", len(data))
        lextra, cextra, offset = e.get("lextra", b""), e.get("cextra", b""), len(out)
        out += struct.pack("<IHHHHHIIIHH", 0x04034b50, 20, flags, method, 0, 0, crc, len(comp), usize, len(name), len(lextra)) + name + lextra + comp
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014b50, 20, 20, flags, method, 0, 0, crc, len(comp), usize,
                               len(name), len(cextra), 0, 0, 0, 0, offset) + name + cextra
    cd_offset = len(out)
    out += central + struct.pack("<IHHHHIIH", 0x06054b50, 0, 0, len(entries), len(entries), len(central), cd_offset, len(comment)) + comment
    open(path, "wb").write(bytes(out))


def zip_entries(path):
    """The entries of a zip as raw_zip dicts (deflated, except mimetype)."""
    with zipfile.ZipFile(path) as z:
        return [{"name": i.filename.encode(), "data": z.read(i), "deflate": i.filename != "mimetype"} for i in z.infolist()]


def paragraphs(prefix, n, words=60):
    sentence = "The keeper walked the long path along the cliffs and counted the boats below. "
    return "".join(f"<p>{prefix} paragraph {i + 1}. " + sentence * (words // 14) + "</p>" for i in range(n))


def wav(path, seconds=1.0, rate=24000):
    n = int(seconds * rate)
    pcm = b"".join(struct.pack("<h", int(3000 * math.sin(i * 0.05))) for i in range(n))
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
                + b"data" + struct.pack("<I", len(pcm)) + pcm)


GH_MD = '# GitHub extras\n\nStart.\n\nInline math $E = mc^2$ and $`\\sqrt{x}`$, but costs $5 and $10 stay text, and \\$x\\$ too.\n\n$$\n\\int_0^1 x^2\\,dx = \\frac{1}{3}\n$$\n\n```math\n\\sum_{n=1}^\\infty \\frac{1}{n^2} = \\frac{\\pi^2}{6}\n```\n\nA sentence with a note.[^first] And another.[^second] The first again.[^first]\n\n> [!NOTE]\n> Useful information that users should know.\n\n> [!WARNING]\n> Urgent info that needs immediate attention.\n\n> A plain quotation.\n\nBad math $\\frac{1}{$ here.\n\n[^first]: The first note, with $x^2$ in it.\n[^second]: The second note.\n\n    It has a second paragraph.\n'


GH2_MD = '# More extras\n\nStart.\n\nSmile :smile: and :+1: and :tada:, but :not_an_emoji: and `:smile:` stay, and so does 10:30:45.\n\n```js\nconst x = 1; // a comment\nfunction f(a) { return "s" + a; }\n```\n\n```\na plain block\n```\n\n```nosuchlang\nnot highlighted\n```\n'


def main():
    if SITE.exists():
        shutil.rmtree(SITE)
    reader = SITE / "reader"
    books = reader / "books"
    shelf = SITE / "bookshelf" / "books"
    for d in (books, shelf, SITE / "tts-voices", SITE / "folder-a", SITE / "folder-b"):
        d.mkdir(parents=True)
    # The reader under test, and anything fetched next to it.
    os.symlink(REPO / "index.html", reader / "index.html")
    for name in ("libs", "fonts", "kokoro", "pocket"):
        if (REPO / name).is_dir():
            os.symlink(REPO / name, reader / name)
    # ZONOS3's engine (part of the reader), without any self-hosted models, and a stand-in engine for the tests,
    # which can't run WebGPU (SPINE_TEST.zonosEngine; E-46).
    (reader / "zonos").mkdir()
    os.symlink(REPO / "zonos" / "engine", reader / "zonos" / "engine")
    (SITE / "zonos-fake").mkdir()
    (SITE / "zonos-fake" / "engine.js").write_text(ZONOS_FAKE)
    # Reverb's engine (part of the reader) without its models, and a stand-in engine (SPINE_TEST.reverbEngine: E-50).
    (reader / "reverb").mkdir()
    os.symlink(REPO / "reverb" / "engine", reader / "reverb" / "engine")
    (SITE / "reverb-fake").mkdir()
    (SITE / "reverb-fake" / "reverb.js").write_text(REVERB_FAKE)
    # Self-hosted Reverb files (stand-ins): a finished int4 download (fetch-reverb.sh writes NOTICE.txt last), one
    # that stopped partway, and a site that turns the voice off (REVERB: false: its weights are non-commercial).
    for folder, done in (("reverb-local", True), ("reverb-partial", False)):
        models = SITE / folder / "reverb" / "models"
        for d in ("model/runntime/int4", "codec", "voices"):
            (models / d).mkdir(parents=True)
        (models / "model" / "tokenizer.json").write_text("{}")
        (models / "model" / "runntime" / "int4" / "model.safetensors").write_bytes(b"\0" * 64)
        (models / "codec" / "model.safetensors").write_bytes(b"\0" * 64)
        for v in ("en_female_narrator", "en_male_narrator_1", "fr_female_standard"):
            (models / "voices" / f"{v}.json").write_text(json.dumps({"name": v, "language": v[:2], "transcript": f"Local {v}.",
                "frames": 3, "duration": 0.12, "speech_frames": 3, "codes": list(range(24))}))
        if done:
            (models / "NOTICE.txt").write_text("fetch-reverb.sh\n")
        os.symlink(REPO / "index.html", SITE / folder / "index.html")
        (SITE / folder / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "REVERB": True}))
    # Reverb turned on (it is off by default: E-50), and on with ALLOW_CDN off and nothing self-hosted.
    for folder, cfg in (("reverb-on", {}), ("reverb-nocdn", {"ALLOW_CDN": False, "VOICE_FILES": "/novoices/"})):
        (SITE / folder).mkdir()
        os.symlink(REPO / "index.html", SITE / folder / "index.html")
        (SITE / folder / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "VOICE_FILES": "/reader/", "REVERB": True, **cfg}))
    # Site voices from recordings (REVERB_VOICES): one with its words, one with a .txt beside it, one with neither.
    (SITE / "reverb-voices").mkdir()
    os.symlink(REPO / "index.html", SITE / "reverb-voices" / "index.html")
    (SITE / "tts-voices" / "teller.txt").write_text("Words beside the teller.\n")
    (SITE / "reverb-voices" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "REVERB": True, "REVERB_VOICES": [
        {"name": "Site narrator", "url": "/tts-voices/reverb-clip.wav", "text": "The narrator's words.", "language": "fr"},
        {"name": "Teller", "url": "/tts-voices/teller.wav"}, {"name": "No words", "url": "/tts-voices/second.wav"},
        {"name": "Bad", "url": "ftp://x/y.wav"}, {"name": "Klingon", "url": "/x.wav", "language": "tlh"}]}))
    (SITE / "reverb-off").mkdir()
    os.symlink(REPO / "index.html", SITE / "reverb-off" / "index.html")
    (SITE / "reverb-off" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "REVERB": False}))
    # A folder whose config gives ZONOS3 voices from recordings: one there, one missing (E-48).
    (SITE / "zonos-voices").mkdir()
    os.symlink(REPO / "index.html", SITE / "zonos-voices" / "index.html")
    (SITE / "zonos-voices" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "ZONOS_VOICES": [
        {"name": "Site narrator", "url": "/tts-voices/narrator.wav"}, "Missing = /tts-voices/no-such.wav", {"name": "Bad", "url": "ftp://x/y.wav"}]}))
    # (D-38: one string with a bad entry: the others kept)
    (SITE / "zonos-voices-str").mkdir()
    os.symlink(REPO / "index.html", SITE / "zonos-voices-str" / "index.html")
    (SITE / "zonos-voices-str" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "ZONOS_VOICES": "Good = /tts-voices/narrator.wav | Bad = ftp://x/y.wav"}))
    # Self-hosted ZONOS3 models (stand-ins: the fake engine reads none): a finished download, with fetch-zonos.sh's
    # NOTICE.txt, and one that stopped partway, without it (REVIEW.md E-46 review).
    for folder, done in (("zonos-local", True), ("zonos-partial", False)):
        models = SITE / folder / "zonos" / "models"
        for d in ("backbone", "zac", "voices"):
            (models / d).mkdir(parents=True)
        (models / "backbone" / "manifest.json").write_text("{}")
        (models / "zac" / "manifest.json").write_text("{}")
        (models / "voices" / "voices.json").write_text("[]")
        if done:
            (models / "NOTICE.txt").write_text("fetch-zonos.sh\n")
        os.symlink(REPO / "index.html", SITE / folder / "index.html")
        # (A site voice: zonos-local is a copy from before E-48, with no speaker encoder: round 34 review, M-207.)
        (SITE / folder / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "ZONOS_VOICES": "Narrator = /tts-voices/narrator.wav"}))
    # Linked copies in two folders, each with its own default book and config (per-folder settings).
    # folder-a and folder-b share the reader's libraries and fonts (LIB_FILES); folder-c has its own linked copies
    # and no config.
    shared = {"LIB_FILES": "/reader/", "VOICE_FILES": "/reader/"}
    (SITE / "folder-c").mkdir()
    for folder, title in (("folder-a", "Folder A Book"), ("folder-b", "Folder B Book"), ("folder-c", "Folder C Book")):
        os.symlink(REPO / "index.html", SITE / folder / "index.html")
        epub(SITE / folder / "default.epub", title, [("c1.xhtml", "One", paragraphs(title, 3))], uid=f"urn:{folder}")
    for name in ("libs", "fonts"):
        if (REPO / name).is_dir():
            os.symlink(REPO / name, SITE / "folder-c" / name)
    (SITE / "folder-a" / "reader-config.json").write_text(json.dumps(shared))
    (SITE / "folder-remote").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-remote" / "index.html")
    (SITE / "folder-remote" / "reader-config.json").write_text(json.dumps({**shared, "ALLOW_REMOTE_CONTENT": True, "ALLOW_EXTERNAL_LINKS": False}))
    # ALLOW_CDN off with nothing self-hosted where the config points, and a tampered library.
    for folder, cfg in (("folder-nocdn", {"ALLOW_CDN": False, "LIB_FILES": "/nolibs/", "VOICE_FILES": "/novoices/"}),
                        ("folder-novoice", {"ALLOW_CDN": False, "LIB_FILES": "/reader/", "VOICE_FILES": "/novoices/"}),
                        ("folder-cdn", {"LIB_FILES": "/nolibs/"}),
                        ("folder-partial", {"LIB_FILES": "/reader/", "VOICE_FILES": "/partial/"}),
                        ("folder-badlib", {"ALLOW_CDN": False, "LIB_FILES": "/badlibs/"}),
                        ("folder-keys", {"LIB_FILES": "/reader/", "VOICE_FILES": "/reader/", "shortcuts": False}),
                        ("folder-listen", {"LIB_FILES": "/reader/", "VOICE_FILES": "/reader/", "SLEEP_TIMER": True, "TIME_LEFT": True}),
                        ("folder-sepia", {"LIB_FILES": "/reader/", "theme": "sepia"}),
                        ("folder-locked", {"LIB_FILES": "/reader/", "theme": "sepia", "TIME_LEFT": True,
                                           "LOCKED": ["theme", "TIME_LEFT", "shortcuts", "ALLOW_REMOTE_CONTENT", "bogus"]}),
                        ("folder-keep", {"LIB_FILES": "/reader/", "KEEP_POSITIONS_DAYS": 30, "LOCKED": ["KEEP_POSITIONS_DAYS"]}),
                        # (T-16: settings from a config file.)
                        # (T-20, L-103) Voice files on another site: its server may not allow a Range header.
                        ("folder-remotevoice", {"LIB_FILES": "/reader/", "VOICE_FILES": "http://localhost:8792/voices/"}),
                        ("folder-cfg", {"LIB_FILES": "/reader/", "SEARCH_MAX": 2, "COMIC_PART": 10, "KEEP_POSITIONS_DAYS": 0, "BOOKSHELF": "/shelf2"}),
                        ("folder-noedit", {"LIB_FILES": "/reader/", "EDITING": False}),
                        ("folder-noget", {"LIB_FILES": "/reader/", "GET_URLS": False}),
                        ("folder-bare", {"LIB_FILES": "/reader/", "SHOW_CONTENTS": False, "SHOW_PROGRESS": False, "SHOW_TOPBAR": False}),
                        ("folder-barelock", {"LIB_FILES": "/reader/", "SHOW_TOPBAR": False, "LOCKED": ["SHOW_TOPBAR"]}),
                        ("folder-alttts", {"LIB_FILES": "/reader/", "TTS_SERVER": {"api": "/alt-tts/", "voices": "/alt-voices/"},
                                           "SPAN_MAX": {"server": 60}, "SAVED_AUDIO_MB": 0})):
        (SITE / folder).mkdir()
        os.symlink(REPO / "index.html", SITE / folder / "index.html")
        (SITE / folder / "reader-config.json").write_text(json.dumps(cfg))
    # More reading fonts (ADDITIONAL_FONTS): from Google (one a built-in font already, one not a family name), and one
    # self-hosted as fetch-fonts.sh would (fonts/g-test-face.css, with a real WOFF2 file copied in).
    (SITE / "folder-fonts").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-fonts" / "index.html")
    (SITE / "folder-fonts" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "ADDITIONAL_FONTS": ["Merriweather", "Lexend", "bad<name>", "Noto Serif:ital,wght@0,400;1,400", "42dot Sans"]}))
    fl = SITE / "fontlib"
    (fl / "fonts" / "files").mkdir(parents=True)
    if (REPO / "libs").is_dir():
        os.symlink(REPO / "libs", fl / "libs")
    (fl / "fonts" / "ui.css").write_text("/* interface fonts: none here */\n")
    woff = next((REPO / "fonts" / "files").rglob("*.woff2"), None) if (REPO / "fonts" / "files").is_dir() else None
    if woff: shutil.copy(woff, fl / "fonts" / "files" / "t.woff2")
    (fl / "fonts" / "g-test-face.css").write_text('@font-face{font-family:"Test Face";src:url(files/t.woff2) format("woff2")}\n')
    (SITE / "folder-fonts-local").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-fonts-local" / "index.html")
    (SITE / "folder-fonts-local" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/fontlib/", "ADDITIONAL_FONTS": "Test Face"}))
    # The site's own top bar: the contents button's word, and a logo with or without a link (a wide picture, and a
    # tall one; a link that isn't a web address is refused).
    for folder, cfg in (("folder-brand", {"LIB_FILES": "/reader/", "CONTENTS_TITLE": "", "NAVBAR_ICON": "logo.png", "NAVBAR_LINK": "/reader/books/notes.md"}),
                        ("folder-brand2", {"LIB_FILES": "/reader/", "CONTENTS_TITLE": "Chapters ✦", "NAVBAR_ICON": "tall.svg", "NAVBAR_LINK": "javascript:alert(1)"}),
                        ("folder-brand3", {"LIB_FILES": "/reader/", "NAVBAR_ICON": "logo.png", "NAVBAR_LINK": "www.example.com/home", "NAVBAR_ALT": "Example Press"})):
        (SITE / folder).mkdir()
        os.symlink(REPO / "index.html", SITE / folder / "index.html")
        (SITE / folder / "reader-config.json").write_text(json.dumps(cfg))
    # A top bar with none of its buttons (SHOW_READ_ALOUD and the rest): all of them are in Settings' Text settings.
    (SITE / "folder-notools").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-notools" / "index.html")
    (SITE / "folder-notools" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", **{k: False for k in (
        "SHOW_READ_ALOUD", "SHOW_FONT_MENU", "SHOW_THEME_BUTTON", "SHOW_LAYOUT_BUTTON", "SHOW_FULLSCREEN_BUTTON", "SHOW_TEXT_SIZE",
        "SHOW_LINE_SPACING", "SHOW_TEXT_WIDTH", "SHOW_OPEN_BUTTON", "SHOW_REFRESH_BUTTON", "SHOW_SETTINGS_BUTTON")}}))
    # Settings not shown: line spacing stays in the bar on phones (round 28 review, L-378).
    (SITE / "folder-noset").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-noset" / "index.html")
    (SITE / "folder-noset" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "SHOW_SETTINGS_BUTTON": False}))
    (SITE / "folder-math").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-math" / "index.html")
    (SITE / "folder-math" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "MATH_DELIMITERS": ["\\(", "$$"]}))
    # Site themes (E-39): one the folder's default, one with its interface colours, one left out (a bad colour).
    (SITE / "folder-themes").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-themes" / "index.html")
    (SITE / "folder-themes" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "theme": "Ocean", "THEMES": [
        {"name": "Ocean", "dark": True, "page": "#0b2533", "text": "#e6f1f5", "accent": "#4fb3d9"},
        {"name": "Paper", "page": "#fbf7ee", "text": "#222222", "accent": "#a33", "ui": "#e9e2d0", "uiText": "#111111"},
        {"name": "Bad", "page": "red;background:url(x)", "text": "#000", "accent": "#000"},
        # (E-40: light by its flag on a dark page, with colours of its own for keywords and notes)
        {"name": "Odd", "dark": False, "page": "#202020", "text": "#f0f0f0", "accent": "#ffcc00", "code": {"keyword": "#ff00ff"}, "alerts": {"note": "#00ffff"}}]}))
    (SITE / "folder-dollar").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-dollar" / "index.html")
    (SITE / "folder-dollar" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "MATH_DELIMITERS": ["$"]}))
    # (round 36, L-441: an id that won't be used as given, before one that will)
    (SITE / "folder-themes-ids").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-themes-ids" / "index.html")
    (SITE / "folder-themes-ids" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "THEMES": [
        {"name": "Paper", "id": "paper", "page": "#fbf7ee", "text": "#222222", "accent": "#aa3333"},
        {"name": "Ink", "id": "s-paper", "page": "#101010", "text": "#eeeeee", "accent": "#3388ff"}]}))
    # Site themes whose names have no Latin letters, or are alike as ids (round 34 review, M-209).
    (SITE / "folder-themes-cyr").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-themes-cyr" / "index.html")
    (SITE / "folder-themes-cyr" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "theme": "Светлая", "THEMES": [
        {"name": "Тёмная", "dark": True, "page": "#000000", "text": "#eeeeee", "accent": "#88aaff"},
        {"name": "Светлая", "page": "#fafaf0", "text": "#111111", "accent": "#aa3300"},
        {"name": "C", "page": "#ffffff", "text": "#000000", "accent": "#0000aa"},
        {"name": "C++", "page": "#eeeeff", "text": "#000000", "accent": "#0000aa"}]}, ensure_ascii=False))
    (SITE / "folder-brand" / "logo.png").write_bytes(png(300, 50, (30, 90, 160)))
    (SITE / "folder-brand3" / "logo.png").write_bytes(png(300, 50, (30, 90, 160)))
    (SITE / "folder-brand2" / "tall.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="80"><rect width="20" height="80" fill="purple"/></svg>')
    # Self-hosted Pocket TTS with every library and runtime file but only the 8-bit model files (REVIEW.md
    # M-27): the full-precision model must come from the CDN. The stand-in worker answers "init" with an error
    # that names the addresses it was given.
    (SITE / "folder-pocket-partial").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-pocket-partial" / "index.html")
    (SITE / "folder-pocket-partial" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "VOICE_FILES": "/pocket-partial/"}))
    # The same files with the CDNs off: only the 8-bit model is here (round 20: the reader's precision setting).
    (SITE / "folder-pocket-int8").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-pocket-int8" / "index.html")
    (SITE / "folder-pocket-int8" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "VOICE_FILES": "/pocket-partial/", "ALLOW_CDN": False}))
    pp = SITE / "pocket-partial" / "pocket"
    for f in ("lib/binary.js", "lib/tokenizer.js", "ort/ort.min.mjs", "ort/ort-wasm-simd-threaded.mjs", "ort/ort-wasm-simd-threaded.wasm"):
        (pp / f).parent.mkdir(parents=True, exist_ok=True); (pp / f).write_text("// stand-in\n")
    (pp / "lib/worker.js").write_text("self.onmessage = e => { const m = e.data; self.postMessage({ type: 'error', id: m.id, "
                                      "error: 'stand-in: model ' + m.payload.modelBaseUrl + ' ort ' + m.payload.ortBaseUrl }); };\n")
    model = pp / "model" / "english_2026-04"
    model.mkdir(parents=True)
    (model / "bundle.json").write_text('{"bundle_name": "english_2026-04"}')
    for f in ("tokenizer.model", "voices.bin", "text_conditioner_int8.onnx", "flow_lm_main_int8.onnx", "flow_lm_flow_int8.onnx", "mimi_decoder_int8.onnx"):
        (model / f).write_bytes(b"stand-in")
    # (T-20, L-165) A Pocket TTS stand-in that starts, then crashes when asked to speak; every file self-hosted.
    (SITE / "folder-pocket-crash").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-pocket-crash" / "index.html")
    (SITE / "folder-pocket-crash" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "VOICE_FILES": "/pocket-crash/", "ALLOW_CDN": False}))
    pc = SITE / "pocket-crash" / "pocket"
    for f in ("lib/binary.js", "lib/tokenizer.js", "ort/ort.min.mjs", "ort/ort-wasm-simd-threaded.mjs", "ort/ort-wasm-simd-threaded.wasm"):
        (pc / f).parent.mkdir(parents=True, exist_ok=True); (pc / f).write_text("// stand-in\n")
    (pc / "lib/worker.js").write_text(
        "self.onmessage = e => { const m = e.data;\n"
        "  if (m.type === 'init') { self.postMessage({ type: 'ready', bundle: { predefinedVoices: ['alba'], sampleRate: 24000 } }); self.postMessage({ type: 'result', id: m.id, result: {} }); }\n"
        "  else if (m.type === 'generate') setTimeout(() => { throw new Error('stand-in crash'); });\n"
        "  else if (m.type === 'loadBuiltinVoice') self.postMessage({ type: 'result', id: m.id, result: { ref: 1 } });\n"
        "  else self.postMessage({ type: 'result', id: m.id, result: {} }); };\n")
    cm = pc / "model" / "english_2026-04"
    cm.mkdir(parents=True)
    (cm / "bundle.json").write_text('{"bundle_name": "english_2026-04"}')
    for f in ("tokenizer.model", "voices.bin", "text_conditioner.onnx", "flow_lm_main.onnx", "flow_lm_flow.onnx", "mimi_decoder.onnx"):
        (cm / f).write_bytes(b"stand-in")
    # An empty default book name, which would be the reader's own page (REVIEW.md L-83).
    (SITE / "folder-emptydefault").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-emptydefault" / "index.html")
    (SITE / "folder-emptydefault" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "DEFAULT_BOOK": ""}))
    # A folder whose default list is set in its config, ending in a text file (DEFAULT_BOOK as a list).
    (SITE / "folder-list").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-list" / "index.html")
    (SITE / "folder-list" / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "DEFAULT_BOOK": ["missing.epub", "missing.md", "story.txt"]}))
    (SITE / "folder-list" / "story.txt").write_text("A Listed Story\n\nOpened as the third default in the list.\n")
    # Numbers out of range in a config (REVIEW.md L-55): 1e999 is Infinity to JSON.parse.
    (SITE / "folder-nums").mkdir()
    os.symlink(REPO / "index.html", SITE / "folder-nums" / "index.html")
    (SITE / "folder-nums" / "reader-config.json").write_text('{"LIB_FILES": "/reader/", "LOOKAHEAD_SEC": 1e999, "fontSize": 250, "lineSpacing": 3}')
    # Kokoro's library and runtime self-hosted, but not its model: the model must come from the pinned revision.
    if (REPO / "kokoro" / "kokoro.web.js").exists():
        (SITE / "partial" / "kokoro").mkdir(parents=True)
        for name in ("kokoro.web.js", "ort"):
            os.symlink(REPO / "kokoro" / name, SITE / "partial" / "kokoro" / name)
    (SITE / "badlibs" / "libs").mkdir(parents=True)
    (SITE / "badlibs" / "libs" / "jszip.min.js").write_text("window.JSZip = { tampered: true };")
    (SITE / "folder-b" / "reader-config.json").write_text(json.dumps({**shared,
        "theme": "dark", "layout": "one", "ALLOW_EXTERNAL_LINKS": False, "LOOKAHEAD_SEC": 30, "unknownSetting": 1}))

    # A long three-chapter book (search, time left, read-aloud across chapters).
    epub(books / "long.epub", "The Long Book", [
        ("c1.xhtml", "Chapter One", "<h1>Chapter One</h1>" + paragraphs("First", 12) + "<p>The lighthouse café opened at dawn.</p>"),
        ("c2.xhtml", "Chapter Two", "<h1>Chapter Two</h1>" + paragraphs("Second", 12) + "<p>He said, “I don’t think so.”</p>"),
        ("c3.xhtml", "Chapter Three", "<h1>Chapter Three</h1>" + paragraphs("Third", 4)),
    ], uid="urn:long")
    # A print-only style block, which mustn't apply on screen (REVIEW.md M-24).
    epub(books / "print-style.epub", "Print Style", [("c1.xhtml", "One", "<h1>One</h1><p>Seen on screen.</p>", '<style media="print">p{display:none}</style>')], uid="urn:print-style")
    # Spine items that aren't XHTML (REVIEW.md M-25): an SVG page, a picture with an XHTML fallback in another
    # folder, and a picture with none; a chapter in UTF-16 and one in Shift_JIS (M-26).
    sjis = xhtml("Sjis", "<p>日本語の本です。</p>").replace('encoding="utf-8"', 'encoding="Shift_JIS"').encode("shift_jis")
    epub_items(books / "odd-spine.epub", "Odd Spine", [
        ("svg", "cover.svg", "image/svg+xml", ""),
        ("img", "plate.png", "image/png", 'fallback="fb"'),
        ("fb", "pages/plate.xhtml", "application/xhtml+xml", ""),
        ("pic", "bare.png", "image/png", ""),
        ("u16", "u16.xhtml", "application/xhtml+xml", ""),
        ("sj", "sjis.xhtml", "application/xhtml+xml", ""),
        ("plate", "plate2.png", "image/png", ""),
    ], ["svg", "img", "pic", "u16", "sj"], {
        "cover.svg": '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"><rect width="300" height="200" fill="#4a8"/><text x="20" y="100">Drawn cover words</text></svg>',
        "plate.png": png(30, 20, (200, 0, 0)), "plate2.png": png(64, 48, (0, 200, 0)), "bare.png": png(50, 40, (0, 0, 200)),
        "pages/plate.xhtml": xhtml("Plate", '<p>Fallback page.</p><p><img id="fb-img" src="../plate2.png" alt="plate"/></p>'),
        "u16.xhtml": xhtml("U16", "<p>Sixteen-bit café text.</p>").replace('encoding="utf-8"', 'encoding="UTF-16"').encode("utf-16"),
        "sjis.xhtml": sjis,
    }, "urn:odd-spine")
    # UTF-8 under stale or wrong declarations, which must stay UTF-8, and real Latin-1 that says so (M-26 review).
    utf = "<p>café – “quoted”</p>"
    epub_items(books / "stale-charset.epub", "Stale Charset", [
        ("a", "a.xhtml", "application/xhtml+xml", ""), ("b", "b.xhtml", "application/xhtml+xml", ""), ("c", "c.xhtml", "application/xhtml+xml", ""),
    ], ["a", "b", "c"], {
        "a.xhtml": ('<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><meta http-equiv="Content-Type" '
                    'content="text/html; charset=iso-8859-1"/><title>A</title></head><body>' + utf + '</body></html>').encode("utf-8"),
        "b.xhtml": ('<?xml version="1.0" encoding="iso-8859-1"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>B</title></head><body>'
                    + utf + '</body></html>').encode("utf-8"),
        "c.xhtml": ('<?xml version="1.0" encoding="iso-8859-1"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head><body>'
                    '<p>Latin crème brûlée.</p></body></html>').encode("latin-1"),
    }, "urn:stale-charset")
    # An old Windows-1252 Markdown file that mentions a UTF-8 <meta> (not sniffed in Markdown: round 11 review).
    (books / "latin-tips.md").write_bytes('# Old\n\nWrite `<meta charset="utf-8">` in new pages. Café crème brûlée.\n'.encode("cp1252"))
    (books / "tips.md").write_text('# Tips\n\nWrite `<meta charset="windows-1252">` only if you mean it: café – “quoted”.\n', encoding="utf-8")
    # Contents entries listed out of order within one file, and one whose heading isn't there (L-119, L-118).
    epub_items(books / "toc-order.epub", "Toc Order", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("c2", "c2.xhtml", "application/xhtml+xml", "")], ["c1", "c2"], {
        "c1.xhtml": xhtml("C1", '<h2 id="a">First</h2><p>First part text.</p><h2 id="b">Second</h2><p>Second part text.</p>'),
        "c2.xhtml": xhtml("C2", '<p>Third part text.</p>'),
    }, "urn:toc-order", nav=[("c1.xhtml#b", "Second"), ("c1.xhtml#a", "First"), ("c2.xhtml#nowhere", "Third")])
    # Fonts obfuscated as EPUB allows (L-88): IDPF (SHA-1 of the identifier) and Adobe (the urn:uuid's bytes).
    import hashlib
    font = b"\x00\x01\x00\x00" + bytes((i * 7 + 3) % 256 for i in range(3000))
    def obfuscated(key, n):
        return bytes(b ^ key[i % len(key)] if i < n else b for i, b in enumerate(font))
    enc = lambda alg: f"""<?xml version="1.0"?><encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
<enc:EncryptedData><enc:EncryptionMethod Algorithm="{alg}"/><enc:CipherData><enc:CipherReference URI="OEBPS/f.ttf"/></enc:CipherData></enc:EncryptedData></encryption>"""
    style = '<style>@font-face{font-family:Obf;src:url(f.ttf)} p{font-family:Obf}</style>'
    for name, uid, alg, key, n in (("obf-idpf", " urn:isbn:9780000000001 ", "http://www.idpf.org/2008/embedding", hashlib.sha1(b"urn:isbn:9780000000001").digest(), 1040),
                                   ("obf-adobe", "urn:uuid:0123abcd-4567-89ef-0123-456789abcdef", "http://ns.adobe.com/pdf/enc#RC", bytes.fromhex("0123abcd456789ef0123456789abcdef"), 1024)):
        epub(books / f"{name}.epub", name, [("c1.xhtml", "One", "<p>Obfuscated font text.</p>", style)], uid=uid,
             extra={"OEBPS/f.ttf": obfuscated(key, n), "META-INF/encryption.xml": enc(alg)})
    (books / "obf-font.bin").write_bytes(font)
    # (T-20, L-94) A folder book: text, two picture pages, text.
    epub(books / "pics-src.epub", "Pictures Folder", [("c1.xhtml", "Words", "<p>Opening words.</p>"), ("c2.xhtml", "Pic A", '<p><img src="pic.png" alt=""/></p>'),
         ("c3.xhtml", "Pic B", '<p><img src="pic.png" alt=""/></p>'), ("c4.xhtml", "More", "<p>Closing words.</p>")], uid="urn:pics-dir",
         extra={"OEBPS/pic.png": png(40, 30, (90, 160, 90))})
    with zipfile.ZipFile(books / "pics-src.epub") as z0:
        z0.extractall(books / "pics-dir")
    (books / "pics-src.epub").unlink()
    # (T-20, L-170) A folder book of three chapters, for searches while it is still being indexed.
    epub(books / "search-src.epub", "Search Folder", [("c1.xhtml", "One", "<p>Alpha words here.</p>"), ("c2.xhtml", "Two", "<p>Zebra unique words.</p>"),
         ("c3.xhtml", "Three", "<p>Gamma words here.</p>")], uid="urn:search-dir")
    with zipfile.ZipFile(books / "search-src.epub") as z0:
        z0.extractall(books / "search-dir")
    (books / "search-src.epub").unlink()
    # (T-20) The IDPF one unpacked as a folder book, whose font is fetched from the server.
    with zipfile.ZipFile(books / "obf-idpf.epub") as z0:
        z0.extractall(books / "obf-dir")
    # (T-20, L-137) The same, but encryption.xml names the font in another case than the file: found by its folded name.
    epub(books / "obf-case.epub", "obf-case", [("c1.xhtml", "One", "<p>Obfuscated font text.</p>", style)], uid=" urn:isbn:9780000000001 ",
         extra={"OEBPS/f.ttf": obfuscated(hashlib.sha1(b"urn:isbn:9780000000001").digest(), 1040),
                "META-INF/encryption.xml": enc("http://www.idpf.org/2008/embedding").replace("OEBPS/f.ttf", "OEBPS/F.TTF")})
    # (T-20, L-153) A part of the book that isn't a page or a picture (a PDF): a note, not searched or read aloud.
    # (L-172: and one with no media type, known by its name.)
    epub_items(books / "nonpage.epub", "Non Page", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("pdf", "doc.pdf", "application/pdf", ""),
        ("snd", "track.mp3", "", ""), ("c2", "c2.xhtml", "application/xhtml+xml", "")], ["c1", "pdf", "snd", "c2"],
        {"c1.xhtml": xhtml("One", "<p>First words here.</p>"), "doc.pdf": b"%PDF-1.4 not really", "track.mp3": b"ID3 not really",
         "c2.xhtml": xhtml("Two", "<p>Last words here.</p>")}, "urn:nonpage")
    # Round 13 review: markup that only appears on reading back (mutation) carrying styles, srcset and a relative
    # src; var() inside image-set(); XHTML files named .html; namespaces in the importing sheet and in strings;
    # a damaged picture.
    mx = ('&lt;/style&gt;&lt;form&gt;&lt;math&gt;&lt;mtext&gt;&lt;/form&gt;&lt;form&gt;&lt;mglyph&gt;&lt;xmp&gt;&lt;/math&gt;'
          '&lt;style&gt;body{background:url(' + REMOTE + '/mx-css.png)}&lt;/style&gt;'
          '&lt;img srcset="' + REMOTE + '/mx-srcset.png 1x" src="mx-local.png"&gt;&lt;p style="background:url(' + REMOTE + '/mx-attr.png)"&gt;MXP&lt;/p&gt;&lt;/xmp&gt;')
    epub_items(books / "mutation-css.epub", "Mutation CSS", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", "<p>Hello</p><style>" + mx + "</style><p>after</p>")}, "urn:mutation-css")
    varcss = (':root{--x:"' + REMOTE + '/var-a.png"; --y:"' + REMOTE + '/var-b.png"; --rel:"var-rel.png"}'
              ' #a{background-image:image-set(var(--x) 1x)} #b{background-image:-webkit-image-set(var(--y) 1x)} #c{background-image:image-set(var(--rel) 1x)}')
    epub_items(books / "var-image.epub", "Var Image", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<p id="a">A</p><p id="b">B</p><p id="c">C</p>', "<style>" + varcss + "</style>")}, "urn:var-image")
    epub_items(books / "xhtml-named-html.epub", "Xhtml Named Html", [("c1", "c1.html", "application/xhtml+xml", "")], ["c1"],
               {"c1.html": xhtml("One", '<p>Before <a id="pg5"/>after the anchor.</p><div class="sep"/><p id="last">Last paragraph.</p>', "<style>.sep{display:none}</style>")}, "urn:xhtml-named-html")
    epub_items(books / "ns-sheet.epub", "Ns Sheet", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("s", "style.css", "text/css", ""), ("a", "a.css", "text/css", "")], ["c1"], {
        "c1.xhtml": xhtml("One", '<p id="n1" epub:type="x">namespaced</p><p id="q">q</p>', '<link rel="stylesheet" href="style.css"/>'),
        "style.css": '@import "a.css";\n@namespace epub "http://www.idpf.org/2007/ops";\np[epub|type~="x"]{color:rgb(255, 0, 0)}\n',
        "a.css": 'h1{color:blue}\n#q::after{content:"@namespace zz;"}\n'}, "urn:ns-sheet")
    # A picture with a wrong checksum (round 13 review: the page shows, without it), and a book whose first
    # chapter can't be inflated (opened after another book: that book's page mustn't stay).
    def damage(path, name, how):
        b = bytearray(path.read_bytes())
        with zipfile.ZipFile(path) as z: info = z.getinfo(name)
        if how == "crc":
            struct.pack_into("<I", b, info.header_offset + 14, info.CRC ^ 1)
            i = 0
            while (i := b.find(b"PK\x01\x02", i)) >= 0:
                n = struct.unpack_from("<H", b, i + 28)[0]
                if b[i + 46:i + 46 + n] == name.encode(): struct.pack_into("<I", b, i + 16, info.CRC ^ 1)
                i += 4
        else:   # garble the deflated data
            n, x = struct.unpack_from("<HH", b, info.header_offset + 26)
            at = info.header_offset + 30 + n + x
            for k in range(at, at + min(8, info.compress_size)): b[k] = 0xFF
        path.write_bytes(bytes(b))
    epub(books / "bad-picture.epub", "Bad Picture", [("c1.xhtml", "One", '<p>The text of chapter one.</p><p><img src="pic.png" alt="p"/></p>')],
         uid="urn:bad-picture", extra={"OEBPS/pic.png": png(20, 20, (200, 0, 0))})
    damage(books / "bad-picture.epub", "OEBPS/pic.png", "crc")
    epub(books / "bad-first.epub", "Bad First", [("c1.xhtml", "One", paragraphs("Broken", 3)), ("c2.xhtml", "Two", "<p>Second chapter.</p>")], uid="urn:bad-first")
    damage(books / "bad-first.epub", "OEBPS/c1.xhtml", "deflate")
    # Text, two picture pages, then text again (T-20): reading passes the pictures and goes on to the text.
    epub(books / "text-pictures-text.epub", "Text Pictures Text", [("c1.xhtml", "Words", "<p>Opening words.</p>")]
         + [(f"p{i}.xhtml", f"Plate {i}", f'<p><img src="p{i}.png" alt=""/></p>') for i in (2, 3)]
         + [("c4.xhtml", "More", "<p>Closing words after the plates.</p>")],
         uid="urn:text-pictures-text", extra={f"OEBPS/p{i}.png": png(40, 30, (90, 60 * i, 120)) for i in (2, 3)})
    # MathML with links on it, which Firefox would follow (L-138).
    epub(books / "math-links.epub", "Math Links", [("c1.xhtml", "One", '<p>Formula: <math xmlns="http://www.w3.org/1998/Math/MathML" id="m" href="https://example.org/"><mi id="mi" href="#x">x</mi></math></p>')], uid="urn:math-links")
    # Many short paragraphs (round 13 review): passages quick enough to see a pause stop them.
    epub(books / "short-lines.epub", "Short Lines", [("c1.xhtml", "Lines", "".join(f"<p>Line {i} is short.</p>" for i in range(1, 61)))], uid="urn:short-lines")
    # Files in other encodings (M-26): Shift_JIS HTML that says so, UTF-16 text with a mark.
    (books / "sjis.html").write_bytes('<html><head><meta charset="shift_jis"><title>本</title></head><body><p>日本語の本です。</p></body></html>'.encode("shift_jis"))
    (books / "u16.txt").write_bytes("Sixteen-bit plain text, café.\n".encode("utf-16"))
    # Three short chapters as an extracted folder (round 11 review): a chapter that fails to load once while
    # it is looked at ahead must still be read.
    epub(books / "abc.epub", "ABC", [(f"c{i}.xhtml", n, f"<p>{n} words here.</p>") for i, n in ((1, "Alpha"), (2, "Bravo"), (3, "Charlie"))], uid="urn:abc")
    with zipfile.ZipFile(books / "abc.epub") as z:
        z.extractall(books / "abc")
    # The same with chapter 2 missing from the folder (round 11 review): reading stops there, on chapter 1.
    with zipfile.ZipFile(books / "abc.epub") as z:
        z.extractall(books / "abc-missing")
    (books / "abc-missing" / "OEBPS" / "c2.xhtml").unlink()
    # Text, then only pictures to the end (REVIEW.md M-23): reading past the text mustn't turn to the last page.
    epub(books / "text-then-pictures.epub", "Text Then Pictures", [("c1.xhtml", "Words", "<h1>Words</h1><p>Only a few words here.</p>")]
         + [(f"p{i}.xhtml", f"Plate {i}", f'<p><img src="p{i}.png" alt=""/></p>') for i in (2, 3)],
         uid="urn:text-then-pictures", extra={f"OEBPS/p{i}.png": png(40, 30, (90, 60 * i, 120)) for i in (2, 3)})
    epub(books / "latin.epub", "Liber", [("c1.xhtml", "Unum", "<h1>Unum</h1><p>Gallia est omnis divisa in partes tres.</p>")], uid="urn:latin", lang="la")
    epub(books / "french.epub", "Le Livre", [("c1.xhtml", "Un", "<h1>Un</h1><p>Il était une fois.</p>")], uid="urn:french", lang="fr")
    # A large book: about 5 MB, mostly a file it never shows, and a picture in chapter 3 (REVIEW.md L-16).
    epub(books / "big.epub", "The Big Book", [
        ("c1.xhtml", "Big One", "<h1>Big One</h1>" + paragraphs("Big", 3)),
        ("c2.xhtml", "Big Two", "<h1>Big Two</h1>" + paragraphs("Big", 3)),
        ("c3.xhtml", "Big Three", '<h1>Big Three</h1><p><img id="big-pic" src="pic.png" alt="pic"/></p>'),
    ], uid="urn:big", extra={"OEBPS/pic.png": png(80, 60, (40, 120, 200)), "OEBPS/unused.bin": os.urandom(5_000_000)})
    # A book with an empty stylesheet (a zero-length file in the archive) (REVIEW.md H-3).
    epub(books / "empty-file.epub", "Empty File", [("c1.xhtml", "One", "<h1>One</h1><p>Text.</p>", '<link rel="stylesheet" href="empty.css"/><link rel="stylesheet" href="empty-deflated.css"/>')],
         uid="urn:empty-file", extra={"OEBPS/empty.css": b""})
    # ... and one marked deflated with no data at all (some archivers write empty files so).
    entries = [{**e, "deflate": e["deflate"] and e["name"] != b"OEBPS/empty.css"} for e in zip_entries(books / "empty-file.epub")]
    raw_zip(books / "empty-file.epub", entries + [{"name": b"OEBPS/empty-deflated.css", "data": b"", "method": 8}])
    # Unusual archives for the in-place reader (REVIEW.md T-6, M-7 to M-9, L-22, L-23).
    base = [("c1.xhtml", "First", "<h1>First</h1>" + paragraphs("Odd", 2)), ("c2.xhtml", "Second", "<h1>Second</h1><p>Second chapter.</p>")]
    epub(books / "dirs.epub", "Directory Entries", base, uid="urn:dirs")
    with zipfile.ZipFile(books / "dirs.epub", "a") as z:
        for d in ("OEBPS/", "OEBPS/images/", "META-INF/"):
            z.writestr(zipfile.ZipInfo(d), b"")
    epub(books / "comment.epub", "Archive Comment", base, uid="urn:comment")
    with zipfile.ZipFile(books / "comment.epub", "a") as z:
        z.comment = b"notes: PK\x05\x06 is not the end record " + b"x" * 40
    epub(books / "local-extra.epub", "Local Extra", base + [("c3.xhtml", "Third", '<h1>Third</h1><p><img id="le-pic" src="pic.png" alt="p"/></p>')],
         uid="urn:local-extra", extra={"OEBPS/pic.png": png(30, 20, (10, 200, 10))})
    entries = zip_entries(books / "local-extra.epub")
    for e in entries:   # a local header extra field much longer than the central one: the data needs a second read
        if e["name"] == b"OEBPS/pic.png":
            e["lextra"] = struct.pack("<HH", 0xCAFE, 300) + b"\0" * 300
    raw_zip(books / "local-extra.epub", entries)
    epub(books / "bomb.epub", "Bomb", base, uid="urn:bomb")
    entries = zip_entries(books / "bomb.epub")
    for e in entries:   # chapter 2 inflates to far more than it declares
        if e["name"] == b"OEBPS/c2.xhtml":
            e["data"] = e["data"].replace(b"Second chapter.", b"Second chapter. " + b"A" * 200000)
            e["usize"] = 1000
    raw_zip(books / "bomb.epub", entries)
    epub(books / "method99.epub", "Odd Method", base, uid="urn:method99")
    entries = zip_entries(books / "method99.epub") + [{"name": b"OEBPS/unused.bin", "data": b"xyz", "method": 99}]
    raw_zip(books / "method99.epub", entries)
    # A chapter whose stored name isn't UTF-8 (old archivers), with the real name in a Unicode Path field.
    uni = "ch\u00e4pter.xhtml"
    epub(books / "unicode-path.epub", "Unicode Path", [(uni, "Chapter", "<h1>Umlaut chapter</h1><p>Found by its Unicode name.</p>")], uid="urn:unicode-path")
    entries = zip_entries(books / "unicode-path.epub")
    for e in entries:
        if e["name"] == ("OEBPS/" + uni).encode():
            cp = ("OEBPS/" + uni).encode("cp437")
            e["cextra"] = struct.pack("<HHBI", 0x7075, 5 + len(e["name"]), 1, zlib.crc32(cp) & 0xFFFFFFFF) + e["name"]
            e["name"] = cp
    raw_zip(books / "unicode-path.epub", entries)
    # ZIP64 structures (as in archives with very many files): read by JSZip, not in place.
    limits = zipfile.ZIP_FILECOUNT_LIMIT
    zipfile.ZIP_FILECOUNT_LIMIT = 2
    try:
        epub(books / "zip64.epub", "Zip64 Book", base, uid="urn:zip64")
    finally:
        zipfile.ZIP_FILECOUNT_LIMIT = limits
    data = bytearray((books / "zip64.epub").read_bytes())
    end = data.rfind(b"PK\x05\x06")
    data[end + 8:end + 12] = b"\xff\xff\xff\xff"   # the counts say "see the ZIP64 record", as in real ZIP64 archives
    (books / "zip64.epub").write_bytes(bytes(data))
    # Two books of exactly the same size, stored, differing only in their chapter text (a same-size
    # replacement, REVIEW.md L-26; chapters over the 256 KB cache limit, so they are read again), for folders whose server sends a weak ETag or no validators.
    for d in ("weak-etag", "no-validators"):
        (books / d).mkdir()
    for name, letter in (("same-a", "A"), ("same-b", "B")):
        epub(books / f"{name}.epub", "Same Size", [(f"c{i}.xhtml", f"Part {i}", f"<h1>Part {i}</h1><p>{letter * 300000}</p>") for i in range(1, 4)], uid="urn:same-size")
        raw_zip(books / f"{name}.epub", [{**e, "deflate": False} for e in zip_entries(books / f"{name}.epub")])
    assert (books / "same-a.epub").stat().st_size == (books / "same-b.epub").stat().st_size
    # Padding after the end record (some tools add it): still read in place (L-27).
    epub(books / "trailing.epub", "Trailing Bytes", base, uid="urn:trailing")
    with open(books / "trailing.epub", "ab") as f:
        f.write(b"\0" * 100)
    # A Unicode Path field longer than its extra data, and one on a name already marked UTF-8 (L-27): both ignored.
    epub(books / "bad-upath.epub", "Bad Unicode Path", base, uid="urn:bad-upath")
    entries = zip_entries(books / "bad-upath.epub")
    for e in entries:
        if e["name"] == b"OEBPS/c1.xhtml":
            # (with the name's real CRC, so only the size check rejects it)
            e["cextra"] = struct.pack("<HHBI", 0x7075, 200, 1, zlib.crc32(e["name"]) & 0xFFFFFFFF) + b"OEBPS/zz"
        if e["name"] == b"OEBPS/c2.xhtml":
            e["flags"] = 0x800
            e["cextra"] = struct.pack("<HHBI", 0x7075, 5 + 9, 1, zlib.crc32(e["name"]) & 0xFFFFFFFF) + b"OEBPS/zzz"
    raw_zip(books / "bad-upath.epub", entries)
    # Two stray bytes after one chapter's compressed data (REVIEW.md L-42): read, as JSZip and zip tools do.
    epub(books / "junk.epub", "Junk Bytes", base, uid="urn:junk")
    entries = zip_entries(books / "junk.epub")
    for e in entries:
        if e["name"] == b"OEBPS/c2.xhtml":
            e["junk"] = b"\0\0"
    raw_zip(books / "junk.epub", entries)
    # A package path written with a leading slash (L-44).
    with zipfile.ZipFile(books / "dirs.epub") as zin, zipfile.ZipFile(books / "slash.epub", "w", zipfile.ZIP_DEFLATED) as zout:
        for i in zin.infolist():
            d = zin.read(i)
            if i.filename == "META-INF/container.xml":
                d = d.replace(b'full-path="OEBPS/content.opf"', b'full-path="/OEBPS/content.opf"')
            if i.filename == "OEBPS/content.opf":
                d = d.replace(b"Directory Entries", b"Leading Slash")
            zout.writestr(i, d)
    # Links and file names that differ from the manifest in case and Unicode form (L-48): a link to C2.XHTML for
    # c2.xhtml, and a chapter stored under its NFD name (as macOS archivers write it) while the manifest is NFC.
    import unicodedata
    uname = "kapitel-\u00e4.xhtml"
    epub(books / "case.epub", "Case And Form", [("c1.xhtml", "One", '<h1>One</h1><p><a id="to-c2" href="C2.XHTML">to two</a></p>'),
         ("c2.xhtml", "Two", "<h1>Two</h1><p>Second.</p>"), (uname, "Three", "<h1>Three</h1><p>Umlaut file.</p>")], uid="urn:case")
    entries = zip_entries(books / "case.epub")
    for e in entries:
        if e["name"] == ("OEBPS/" + uname).encode():
            e["name"] = unicodedata.normalize("NFD", "OEBPS/" + uname).encode(); e["flags"] = 0x800
    raw_zip(books / "case.epub", entries)
    # A chapter with a wrong checksum, as some archivers write (L-30): read from an upload, refused over HTTP.
    epub(books / "bad-crc.epub", "Bad Checksum", base, uid="urn:bad-crc")
    entries = zip_entries(books / "bad-crc.epub")
    for e in entries:
        if e["name"] == b"OEBPS/c2.xhtml":
            e["crc"] = 0x12345678
    raw_zip(books / "bad-crc.epub", entries)
    # A chapter that says it is 600 MB (L-27): refused with a clear message rather than decompressed.
    epub(books / "huge-entry.epub", "Huge Entry", base, uid="urn:huge-entry")
    entries = zip_entries(books / "huge-entry.epub")
    for e in entries:
        if e["name"] == b"OEBPS/c2.xhtml":
            e["usize"] = 600 << 20
    raw_zip(books / "huge-entry.epub", entries)
    (books / "star-total").mkdir()
    shutil.copy(books / "long.epub", books / "star-total" / "long.epub")
    # Two different books with the same title and no identifier (REVIEW.md L-13).
    for name, n in (("twin-a", 3), ("twin-b", 2)):
        epub(books / f"{name}.epub", "Twin Title", [(f"c{i}.xhtml", f"{name} {i}", f"<h1>{name} part {i}</h1>" + paragraphs(name, 2)) for i in range(1, n + 1)], uid=None)
    # A book using the reader's own ids (REVIEW.md L-11): page counting must still find the real end.
    epub(books / "reader-ids.epub", "Reader Ids", [("c1.xhtml", "One", '<p id="spine-end">Starts here. <a id="to-end" href="#spine-flow">to the end</a></p>'
         + paragraphs("Ids", 30) + '<p id="spine-flow">The end.</p>')], uid="urn:reader-ids")
    # Twin C: twin A's title and file names, different text (REVIEW.md M-10): a different book.
    epub(books / "twin-c.epub", "Twin Title", [(f"c{i}.xhtml", f"twin-c {i}", f"<h1>twin-c part {i}</h1>" + paragraphs("twin-c", 2)) for i in range(1, 4)], uid=None)
    # Twin A after a metadata edit (new author, a date, a cover), and after being given an identifier (M-10).
    def edited(src, dst, change, extra=None):
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for i in zin.infolist():
                data = zin.read(i)
                if i.filename == "OEBPS/content.opf":
                    data = change(data.decode()).encode()
                zout.writestr(i, data)
            for k, v in (extra or {}).items():
                zout.writestr(k, v)
    edited(books / "twin-a.epub", books / "twin-a-edited.epub",
           lambda o: o.replace("<dc:creator>Test Author</dc:creator>", "<dc:creator>Another Author</dc:creator><dc:date>2020-01-01</dc:date>")
                      .replace("</manifest>", '<item id="cover" href="cover.png" media-type="image/png" properties="cover-image"/></manifest>'),
           {"OEBPS/cover.png": png(30, 40, (10, 90, 160))})
    # ... and with its last chapter edited (L-31).
    with zipfile.ZipFile(books / "twin-a.epub") as zin, zipfile.ZipFile(books / "twin-a-last.epub", "w", zipfile.ZIP_DEFLATED) as zout:
        for i in zin.infolist():
            data = zin.read(i)
            if i.filename == "OEBPS/c3.xhtml":
                data = data.replace(b"twin-a part 3", b"twin-a part 3 (revised)")
            zout.writestr(i, data)
    # Mutation: markup in an XHTML <style> that reads back differently once serialized, bringing back a shadow
    # root with a link to another site (round 8 review). Must be cleaned (or refused), never shown.
    mx = ('&lt;/style&gt;&lt;form&gt;&lt;math&gt;&lt;mtext&gt;&lt;/form&gt;&lt;form&gt;&lt;mglyph&gt;&lt;style&gt;&lt;/math&gt;&lt;div id="mx-host"&gt;'
          '&lt;template shadowrootmode="open"&gt;&lt;a id="mx-link" href="https://example.com/mx" target="_blank"&gt;MX&lt;/a&gt;&lt;/template&gt;&lt;/div&gt;')
    epub(books / "mutation.epub", "Mutation", [("c1.xhtml", "One", "<p>Hello mx</p><style>" + mx + "</style><p>after</p>")], uid="urn:mutation")
    # A comic whose entry names use backslashes (older Windows tools), and an EPUB whose entry names start with
    # "/" (round 8 review: both opened before the path changes and must still).
    raw_zip(books / "backslash.cbz", [{"name": f"Vol1\\{i:03d}.png".encode(), "data": png(60, 90, (40 * i, 80, 120))} for i in (1, 2)])
    raw_zip(books / "abs-names.epub", [{**e, "name": e["name"] if e["name"] == b"mimetype" else b"/" + e["name"]} for e in zip_entries(books / "slash.epub")])
    # A 1 MB font named in 300 styles and 300 style attributes (round 8 review): the page stays small.
    epub(books / "font-bomb.epub", "Font Bomb", [("c1.xhtml", "One", "<h1>Fonts</h1>" + '<style>@font-face{font-family:F;src:url(f.ttf)}</style>' * 300
         + '<b style="background:url(f.ttf)">x</b>' * 300 + "<p style='font-family:F'>Text.</p>")], uid="urn:font-bomb",
         extra={"OEBPS/f.ttf": os.urandom(1 << 20)})
    # Six chapters, each with its own picture (REVIEW.md M-16): pictures of far chapters are released.
    epub(books / "pictures.epub", "Pictures", [(f"c{i}.xhtml", f"Pictures {i}", f'<h1>Picture {i}</h1><p><img class="pic" src="p{i}.png" alt="p{i}"/></p>') for i in range(1, 7)],
         uid="urn:pictures", extra={f"OEBPS/p{i}.png": png(40 + i, 30, (30 * i, 90, 120)) for i in range(1, 7)})
    # An extracted book in a folder whose name has ";" and "," (REVIEW.md L-81): its pictures must still load.
    with zipfile.ZipFile(books / "pictures.epub") as z:
        z.extractall(books / "semi;colon,comma")
    # (round 39 review, L-445: a folder book whose name has a space, for Refresh)
    with zipfile.ZipFile(books / "abc.epub") as z:
        z.extractall(books / "folder book")
    # A stylesheet that imports itself 30 times, linked 50 times (REVIEW.md H-6): must open quickly.
    epub(books / "css-fanout.epub", "CSS Fanout", [("c1.xhtml", "One", "<h1>Fanout</h1><p class='f'>Text.</p>",
         '<link rel="stylesheet" href="self.css"/>' * 50)], uid="urn:css-fanout",
         extra={"OEBPS/self.css": ('@import "self.css";\n' * 30 + "/*" + "x" * 1000 + "*/ .f{color:rgb(1, 2, 3)}").encode()})
    # Two different books with the same title, file names and cover page, and no identifier (round 5 review).
    for name in ("cover-x", "cover-y"):
        epub(books / f"{name}.epub", "Covered", [("cover.xhtml", "Cover", '<p><img src="pic.png" alt="cover"/></p>')]
             + [(f"c{i}.xhtml", f"{name} {i}", f"<h1>{name} part {i}</h1>" + paragraphs(name, 4)) for i in (1, 2)],
             uid=None, extra={"OEBPS/pic.png": png(30, 40, (90, 90, 90))})
    # Narrated books (Media Overlays, REVIEW.md T-3): three paragraphs, each a clip of one recording, then a
    # second chapter without narration. B has the same audio path with a longer recording (REVIEW.md M-17).
    def narrated(dst, title, uid, clip, after="<h1>After</h1><p>Not narrated.</p>", extra_files=None):
        wav(books / "narration.wav", 3 * clip)
        narr = [("c1.xhtml", "Narrated", '<h1>Narrated</h1><p id="n1">First narrated paragraph.</p><p id="n2">Second narrated paragraph.</p>'
                 '<p id="n3">Third narrated paragraph.</p><p id="unnarrated">Not narrated, after the last clip.</p>'), ("c2.xhtml", "After", after)]
        smil = ('<?xml version="1.0" encoding="utf-8"?><smil xmlns="http://www.w3.org/ns/SMIL" version="3.0"><body><seq>'
                + "".join(f'<par id="p{i}"><text src="c1.xhtml#n{i}"/><audio src="narration.wav" clipBegin="{(i - 1) * clip:.1f}s" clipEnd="{i * clip:.1f}s"/></par>' for i in (1, 2, 3))
                + '</seq></body></smil>')
        epub(books / "narrated-src.epub", title, narr, uid=uid,
             extra={"OEBPS/c1.smil": smil.encode(), "OEBPS/narration.wav": (books / "narration.wav").read_bytes(), **(extra_files or {})})
        edited(books / "narrated-src.epub", books / dst,
               lambda o: o.replace('<item id="c0" href="c1.xhtml"', '<item id="c0" media-overlay="mo1" href="c1.xhtml"')
                          .replace("</manifest>", '<item id="mo1" href="c1.smil" media-type="application/smil+xml"/></manifest>')
                          .replace("</metadata>", f'<meta property="media:duration">0:00:0{3 * clip:.1f}</meta><meta property="media:active-class">now-reading</meta></metadata>'))
        (books / "narrated-src.epub").unlink(); (books / "narration.wav").unlink()
    narrated("narrated.epub", "Narrated Book", "urn:narrated", 0.6)
    narrated("narrated-b.epub", "Narrated Book B", "urn:narrated-b", 2.0)
    # (T-20, L-93) Narration followed by a page with only a picture.
    narrated("narrated-pic.epub", "Narrated Pic", "urn:narrated-pic", 0.6, after='<p><img src="pic.png" alt=""/></p>', extra_files={"OEBPS/pic.png": png(40, 30, (90, 90, 200))})
    edited(books / "twin-a.epub", books / "twin-a-uid.epub",
           lambda o: o.replace('version="3.0">', 'version="3.0" unique-identifier="uid">')
                      .replace('<dc:title>', '<dc:identifier id="uid">urn:twin-a-given</dc:identifier><dc:title>'))
    shutil.copy(books / "long.epub", shelf / "shelf-only.epub")
    shutil.copy(books / "long.epub", books / "50%off.epub")   # a "%" in the name (REVIEW.md M-1)
    with zipfile.ZipFile(books / "long.epub") as z:
        z.extractall(shelf / "shelf-dir")

    # A book that tries to reach another site in every way a page can, plus links of every kind.
    pic = png(40, 30, (200, 60, 60))
    hostile = f"""<h1>Hostile</h1>
<p>Remote image: <img id="remote-img" src="{REMOTE}/pixel.png" alt="r"/></p>
<p>Inside the book: <img id="local-img" src="pic.png" alt="l"/> and data: <img id="data-img" alt="d" src="data:image/png;base64,{__import__('base64').b64encode(pic).decode()}"/></p>
<p style="background: url('{REMOTE}/inline-bg.png')">Inline style background.</p>
<link rel="stylesheet" href="{REMOTE}/body-link.css"/>
<audio id="aud" autoplay="autoplay" src="{REMOTE}/sound.mp3"></audio>
<video id="vid" poster="{REMOTE}/poster.png"></video>
<p><a id="ping-link" href="c2.xhtml" ping="{REMOTE}/ping">In-book link with a ping</a></p>
<p><a id="web-link" href="https://example.com/">A web link</a></p>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="120" height="60">
  <image xlink:href="{REMOTE}/svg-image.png" width="10" height="10"/>
  <a id="svg-in" xlink:href="c2.xhtml"><rect x="0" y="0" width="50" height="50" fill="green"/></a>
  <a id="svg-out" xlink:href="https://example.com/svg"><rect x="60" y="0" width="50" height="50" fill="blue"/></a>
</svg>
<img src="pic.png" usemap="#m" alt="map" width="40" height="30"/>
<map name="m"><area id="area-in" shape="rect" coords="0,0,20,30" href="c2.xhtml" alt="in"/>
<area id="area-out" shape="rect" coords="20,0,40,30" href="https://example.com/area" alt="out"/></map>
<p class="x">Styled from the head.</p><p style="font-family: Remote">Remote font.</p>
<style>@import "inject.css";</style><p id="after-style">After the body style.</p>
<p><object data="missing-object.svg" type="image/svg+xml"><param name="x" value="y"/><img id="object-fallback" src="pic.png" alt="fallback"/></object></p>
<table id="bg-table" background="pic.png"><tr><td>cell</td></tr></table>
<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><use id="sprite-use" href="pic.png#frag"/><rect id="paint" width="5" height="5" fill="url({REMOTE}/paint.svg#g) red"/></svg>
<div id="shadow-host"><template shadowrootmode="open"><a id="shadow-link" href="https://example.com/shadow">Shadow link</a></template></div>
<p id="str-url">A url( inside a CSS string stays text.</p>
<p class="ws2">After a url( with many spaces.</p><p class="lc">Line continuation inside an address.</p><p class="cm">Quote in a comment.</p><p class="cm2">Comment in url(.</p>
<p id="escapes" style="font-family: '""" + "\\4e2d\\6587" * 16 + """', serif">Many escapes in a row (REVIEW.md: this once froze the page).</p>"""
    # Ways around pattern matching (REVIEW.md H-1, H-2, L-1, L-2), each aimed at both other sites.
    for i, host in enumerate((REMOTE, BLOCKED)):
        hostile += f"""
<p><img class="bypass" src="{host.replace('http:', '')}/protocol-relative.png" alt="pr"/>
<img class="bypass" src="ht&#9;{host[2:]}/tab-in-scheme.png" alt="tab"/>
<IMG class="bypass" SRC="{host}/upper-xhtml.png" alt="up"/></p>
<IFRAME id="upper-iframe-{i}" SRC="{host}/upper-iframe"></IFRAME>
<p style="background: URL({host}/inline-upper.png)">Upper-case URL(</p>
<p style="background-image: image-set('{host}/image-set.png' 1x)">image-set</p>
<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><image width="10" height="10"><set attributeName="href" to="{host}/smil.png" begin="0s"/></image></svg>
<p style="background-image: image-set(linear-gradient(red, rgb(0,0,0)) 1x, '{host}/nested-image-set.png' 2x)">nested image-set</p>
<p style="background-image: im\\61ge-set('{host}/escaped-image-set.png' 1x)">escaped image-set</p>
<p style="background-image: u\\72l({host}/escaped-url.png)">escaped url(</p>
<p style="background-image: url('\\00005c\\00005c{host[7:]}/double-escape.png')">double escape</p>
<p class="cursor-remote" style="cursor: url({host}/cursor.cur), pointer">remote cursor</p>"""
    hostile += f"""
<BASE href="{REMOTE}/base/"/>
<META http-equiv="refresh" content="1;url={REMOTE}/refresh"/>
<meta content="1;url={REMOTE}/refresh?a>b" http-equiv="refresh"/>
<h:base xmlns:h="http://www.w3.org/1999/xhtml" href="{REMOTE}/prefixed-base/"/>
<p id="cursor-missing" style="cursor: url(missing.cur), pointer">missing cursor</p>
<p><img class="bypass" src="missing-local.png" alt="missing"/></p>"""
    style = f"""<style>@import url("{REMOTE}/imported.css"); @import"{BLOCKED}/import-no-space.css";
@import u\\72l(a"b); @\\69mport "{REMOTE}/after-escaped-url.css";
@import url(a\\)"); @\\69mport "{BLOCKED}/after-escaped-paren.css";
@import "{REMOTE}/semi;colon.css";
@import "{REMOTE}/line-continued\\
.css"; @\\69mport "{BLOCKED}/escaped-at-import.css";
.lc {{ background: url("{REMOTE}/line-continued\\
.png") }}
.cm {{ background-image: image-set(/*"*/"{REMOTE}/comment-quote.png" 1x) }}
.cm2 {{ background: url(/*x*/"{REMOTE}/comment-before.png") }}
.ws {{ cursor: url(                                            a") }} .ws2 {{ background-image: image-set(/*"*/"{REMOTE}/after-spaces.png" 1x) }}
.x {{ background: url({REMOTE}/style-bg.png); border: 30px solid; border-image: URL({BLOCKED}/upper-url.png) 30 }}
.x::after {{ content: "x"; background: url(\\68ttp://blocked.example/escaped.png) }}
@font-face {{ font-family: Remote; src: url("{REMOTE}/font.woff2") }}
#str-url::before {{ content: "see url(missing-in-string.png) " }}
.many-escapes {{ content: "\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa\\aaaaaa" }}</style><style>@import "{BLOCKED}/no-semicolon-at-end.css"</style>"""
    epub(books / "hostile.epub", "Hostile Book", [("c1.xhtml", "Hostile", hostile, style),
                                                  ("c2.xhtml", "Target", "<h1>Target chapter</h1><p>Arrived.</p>")],
         uid="urn:hostile", extra={"OEBPS/pic.png": pic,
         # (M-13) an imported sheet that tries to close the body <style> and add markup after it
         "OEBPS/inject.css": b'x{color:red}</style><a id="injected" target="_blank" href="https://example.com/inj">injected</a><style>'})
    # An HTML page (parsed as HTML, so attributes can be unquoted) with document controls the pre-parse
    # stripping must catch (REVIEW.md L-24, T-9).
    (books / "controls.html").write_text(f"""<!doctype html><html><head><title>Controls</title>
<base href={REMOTE}/unquoted'base/>
<meta content="1;url={REMOTE}/refresh?a>b" http-equiv=refresh>
<META HTTP-EQUIV="refresh" CONTENT="1;url={REMOTE}/upper">
<meta name="http-equiv" content="kept">
</head><body><h1>Controls</h1><base-card>Custom element kept.</base-card><p>Don't stop here.</p>
<p><a id="c0-link" href="&#1;{REMOTE}/c0">control character first</a> <a id="pct-frag" href="#100%">percent fragment</a></p>
<p>An unclosed tag that once froze the page follows.</p><base""" + " = a" * 40 + "\n")
    with zipfile.ZipFile(books / "hostile.epub") as z:   # also as an extracted folder: its files come from the site
        z.extractall(books / "hostile-dir")

    # Documents.
    # (E-21) A long Markdown document, for keeping the editor's text and page together, and an HTML page with
    # what the cleaning removes (kept by the editor) and a stale charset.
    (books / "long-notes.md").write_text("# Long notes\n\n" + "".join(f"## Part {k}\n\n" + "".join(f"Paragraph {j} of part {k}, with enough words to wrap across a line or two in the page.\n\n" for j in range(1, 6)) for k in range(1, 31)))
    (books / "kept.html").write_text('<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="windows-1252">\n<title>Kept</title>\n</head>\n<body>\n<h1>Kept</h1>\n<p onclick="alert(1)">Text.</p>\n<script>window.parent.__ran = true;</script>\n<form action="/x"><input name="q"></form>\n</body>\n</html>\n')
    (books / "corpus.md").write_text('# Title with *emphasis*\n\nParagraph with **strong**, *em*, ~~del~~, `code`, a [link](https://example.com "T"), and ![pic](pic.png "P").\nA second line in the same paragraph.\\\nHard break above. Characters: 2 * 3, snake_case, [brackets], a < b and c > d, a | pipe, &amp; and 1. not a list.\n\n## Lists\n\n- one\n- two\n  - nested\n- three\n\n1. first\n2. second\n\n- [ ] task open\n- [x] task done\n\n> A quote\n> with two lines\n>\n> and a second paragraph\n\n```js\nconst x = `y`;\n```\n\n    indented code\n\n---\n\n| Left | Center | Right |\n| :--- | :---: | ---: |\n| a | b | c |\n| `x` | **y** | z\\|w |\n\n<div class="raw">Raw <b>HTML</b> block</div>\n\nFinal paragraph with <span class="k">inline html</span>.\n')
    # (Round 24 review) Documents for the editor's write-back: kept elements in an SVG and a table, <body in a
    # comment and an attribute, a leading rule, a wrapper, comments, markup after </body>, a fragment, XHTML,
    # Markdown escapes, metas, a document's own data-ed-keep, a <pre> starting with blank lines.
    (books / 'svg-table.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>Svg</title></head>\n<body>\n<p>Start.</p>\n<svg viewBox="0 0 10 10"><defs><style>.c{fill:red}</style></defs><rect class="c" width="5" height="5"/><circle r="2"/></svg>\n<table><tr><td>a</td></tr><script>var x=1</script><tr><td>b</td></tr></table>\n</body>\n</html>\n')
    (books / 'trap.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>The &lt;body&gt; tag</title><!-- put <body class="x"> here --></head>\n<body data-x="a>b">\n<p>Start.</p>\n</body>\n</html>\n')
    (books / 'hr.md').write_text('***\n\nIntro text\n\n***\n\nBody\n')
    (books / 'wrap.md').write_text('<div align="center">\n\n# Centered\n\nStart.\n\n</div>\n')
    (books / 'comments.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>C</title></head>\n<body>\n<!-- keep me -->\n<p>Start.</p>\n<div class="w"><!-- section A --><p>In.</p></div>\n</body>\n</html>\n')
    # Round 25 review (reviewer 3's cases): text with one paragraph per line (M-122); one huge paragraph and a huge
    # verse block (L-286); an SVG file used as a resource document (L-287); names that hide the page's methods (L-288).
    rnd = random.Random(1)
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
    paras = [f"Paragraph {i}. " + " ".join(rnd.choice(words) for _ in range(rnd.randint(60, 110))) + "." for i in range(400)]
    (books / "oneline-paras.txt").write_text("Chapter 1\n" + "\n".join(paras[:200]) + "\nChapter 2\n" + "\n".join(paras[200:]) + "\n")
    (books / "oneline.txt").write_text(". ".join(" ".join(rnd.choice(words) for _ in range(12)) for _ in range(9000)) + ".")
    (books / "verse.txt").write_text("\n".join(" ".join(rnd.choice(words) for _ in range(4)) for _ in range(30000)))
    ext_svg = f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="100">
<style>@import url("{REMOTE}/svgdoc-import.css"); rect {{ fill: url({REMOTE}/svgdoc-cssfill.svg#g) }}</style>
<defs><filter id="f"><feImage href="{REMOTE}/svgdoc-feimage.png"/></filter>
<mask id="m"><image href="{REMOTE}/svgdoc-mask-image.png" width="100" height="100"/></mask>
<clipPath id="c"><rect width="50" height="50"/></clipPath>
<g id="a"><image href="{REMOTE}/svgdoc-use-image.png" width="10" height="10"/><image xlink:href="{REMOTE}/svgdoc-use-ximage.png" width="10" height="10"/><rect width="10" height="10" style="fill:url({REMOTE}/svgdoc-stylefill.svg#q)" onclick="x()"/><circle r="5" fill="green"/></g>
</defs><use href="#a"/><script>parent.__svg = 1</script></svg>'''
    svg_page = xhtml("SVG ext", '''<h1>SVG ext</h1>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="100"><use href="ext.svg#a"/></svg>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="100"><use xlink:href="ext.svg#a"/></svg>
<div style="width:50px;height:50px;background:red;filter:url(ext.svg#f)">f</div>
<div style="width:50px;height:50px;background:red;mask:url(ext.svg#m)">m</div>
<div style="width:50px;height:50px;background:red;clip-path:url(ext.svg#c)">c</div>
<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><rect width="50" height="50" fill="url(ext.svg#a)"/><rect width="50" height="50" filter="url(ext.svg#f)"/></svg>
<p>done</p>''')
    epub_items(books / "svgext.epub", "SVG ext", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("ext", "ext.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": svg_page, "ext.svg": ext_svg}, "urn:svgext")
    with zipfile.ZipFile(books / "svgext.epub") as z:
        z.extractall(books / "svgext")
    pic = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
    epub_items(books / "clobber.epub", "Clobber", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("c2", "c2.xhtml", "application/xhtml+xml", ""), ("p", "pic.png", "image/png", "")], ["c1", "c2"],
               {"c1.xhtml": xhtml("Clobber", '<h1>Clobber</h1><img name="getElementById" src="pic.png" alt="g"/><img name="createRange" src="pic.png" alt="g"/><form name="fonts"></form><p id="addEventListener">Some text here for reading.</p><p id="content">Kept id.</p>'),
                "c2.xhtml": xhtml("Two", "<h1>Two</h1><p>Second.</p>"), "pic.png": pic}, "urn:clobber")
    # Round 25 review, loop 2: unwrapped text with blank lines, a stanza and a two-line heading (M-125); hard-wrapped
    # text whose paragraphs are marked by indentation (L-294); a huge paragraph without spaces (L-293); SVG files in
    # Latin-1 and with a stylesheet instruction and href animations (L-291, L-292); a folder book listing a remote
    # file and a missing one (M-124).
    longp = [f"Paragraph {i}. " + " ".join(rnd.choice(words) for _ in range(40)) + "." for i in range(30)]
    (books / "unwrapped-blank.txt").write_text("CHAPTER ONE\nThe Arrival\n\n" + "\n\n".join(longp[:10]) + "\n\nRoses are red\n  violets are blue\nsugar is sweet\n\n" + "\n\n".join(longp[10:]) + "\n")
    ind = []
    for i in range(60):
        words_ = (f"Para{i} " + " ".join(rnd.choice(words) for _ in range(rnd.randint(40, 70))) + ".").split()   # (ending a sentence, as paragraphs do)
        lines, line = [], "    "
        for w in words_:
            if len(line) + len(w) > 108: lines.append(line.rstrip()); line = ""
            line += w + " "
        lines.append(line.rstrip())
        ind.append("\n".join(lines))
    (books / "indented.txt").write_text("\n".join(ind) + "\n")
    (books / "cjk.txt").write_text("".join("これは長い段落の文です" + str(i % 10) + "。" for i in range(9000)))
    svg_l1 = '<?xml version="1.0" encoding="ISO-8859-1"?>\n<?xml-stylesheet href="' + REMOTE + '/svgpi.css" type="text/css"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><g id="a"><text y="20">Caf\u00e9</text><a href="#x"><set attributeName="href" to="' + REMOTE + '/svgset.png"/><animate attributeName="xlink:href" values="' + REMOTE + '/svganim.png"/></a></g></svg>'
    epub_items(books / "svgenc.epub", "SVG enc", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("ext", "ext.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("SVG enc", '<h1>SVG enc</h1><svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><use href="ext.svg#a"/></svg>'), "ext.svg": svg_l1.encode("latin-1")}, "urn:svgenc")
    shutil.copytree(books / "abc", books / "abc-extra")
    opf_p = books / "abc-extra" / "OEBPS" / "content.opf"
    opf_p.write_text(opf_p.read_text().replace("</manifest>", '<item id="remote" href="https://example.com/clip.mp4" media-type="video/mp4"/><item id="gone" href="gone.png" media-type="image/png"/></manifest>'))
    # Round 25 review, loop 3: text shapes the parting must keep: indented paragraphs with chapter headings set off
    # by blank lines; unwrapped text with some lines indented; unwrapped text with scene breaks and short lines.
    def wrap_lines(text, width=70, ind=""):
        out, line = [], ind
        for w in text.split():
            if len(line) + len(w) + 1 > width and line.strip(): out.append(line); line = ""
            line += (" " if line and line != ind else "") + w
        out.append(line)
        return out
    sent = lambda: " ".join(rnd.choice(words) for _ in range(rnd.randint(6, 18))).capitalize() + "."
    rows = []
    for c in ["I", "II", "III", "IV", "V"]:
        rows += ["", f"CHAPTER {c}", ""]
        for _ in range(15): rows += wrap_lines(" ".join(sent() for _ in range(5)), 70, "    ")
    (books / "indent-heads.txt").write_text("\n".join(rows) + "\n")
    (books / "unwrapped-indent.txt").write_text("\n".join(("    " if i % 10 == 3 else "") + " ".join(sent() for _ in range(1 + i % 3)) for i in range(100)) + "\n")
    rows = []
    for s in range(8):
        rows += ['"Yes," he said.' if p % 3 == 1 else " ".join(sent() for _ in range(3)) for p in range(12)] + [""]
    (books / "unwrapped-scenes.txt").write_text("\n".join(rows))
    # Round 25 review, loop 3: a picture declared text/html with a script in it (H-30); nested attr( in a book's CSS
    # (M-129); an animation setting a link's address (L-303); an archive whose files share their data (L-304).
    pic_html = png(4, 4, (200, 30, 30))
    i_end = pic_html.rindex(b"IEND") - 4
    chunk = b"tEXt" + b"c\x00<script>document.title='PWNED'</script>"
    pic_html = pic_html[:i_end] + struct.pack(">I", len(chunk) - 4) + chunk + struct.pack(">I", zlib.crc32(chunk)) + pic_html[i_end:]
    epub_items(books / "typed-pic.epub", "Typed Pic", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("p", "pic.png", "text/html", "")], ["c1"],
               {"c1.xhtml": xhtml("Typed Pic", '<h1>Typed Pic</h1><p><img src="pic.png" alt="a picture"/></p>'), "pic.png": pic_html}, "urn:typed-pic")
    nested = "attr(x " * 12000
    epub_items(books / "attr-nest.epub", "Attr Nest", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("Attr Nest", "<h1>Attr Nest</h1><p>Still here.</p>", f"<style>h1 {{ color: {nested}{')' * 12000} }}</style><style>p {{ color: {nested} }}</style>")}, "urn:attr-nest")
    epub_items(books / "set-href.epub", "Set Href", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("Set Href", f'<h1>Set Href</h1><svg xmlns="http://www.w3.org/2000/svg" width="200" height="40"><a target="_blank"><set attributeName="href" to="{REMOTE}/sneaky"/><text y="20">Click</text></a></svg>')}, "urn:set-href")
    with zipfile.ZipFile(books / "overlap.epub", "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="a.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("a.opf", "x" * 100)
        z.writestr("b.opf", "y" * 100)
    data = bytearray((books / "overlap.epub").read_bytes())
    cd = data.rindex(b"PK\x01\x02b.opf"[:4] + b"")  # (the last central entry: b.opf)
    data[cd + 42:cd + 46] = data[data.rindex(b"PK\x01\x02", 0, cd) + 42:data.rindex(b"PK\x01\x02", 0, cd) + 46]   # (points at a.opf's data)
    (books / "overlap.epub").write_bytes(bytes(data))
    # Round 25 review, loop 4: the text shapes the reviewer wrote (tests/text-shapes/); an XHTML page typed as SVG
    # (H-31) and an SVG typed with a parameter (L-317); a book whose identifier names a document's position key
    # (L-311); files the nginx example sandboxes (M-131).
    for f in (REPO / "tests" / "text-shapes").glob("*.txt"):
        shutil.copy(f, books / f.name)
    fake_svg = '<html xmlns="http://www.w3.org/1999/xhtml"><body><form action="javascript:parent.document.title=\'PWNED\'"><button>Go</button></form></body></html>'
    real_svg = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><rect width="40" height="40" fill="green"/></svg>'
    epub_items(books / "svg-typed.epub", "SVG Typed", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("fake", "fake.svg", "image/svg+xml", ""), ("real", "real.svg", "image/svg+xml; charset=utf-8", "")], ["c1"],
               {"c1.xhtml": xhtml("SVG Typed", '<h1>SVG Typed</h1><p><img id="fake" src="fake.svg" alt="fake"/><img id="real" src="real.svg" alt="real"/></p>'), "fake.svg": fake_svg, "real.svg": real_svg}, "urn:svg-typed")
    epub(books / "uid-clash.epub", "Uid Clash", [("c1.xhtml", "One", "<h1>One</h1>" + paragraphs("Clash", 12)), ("c2.xhtml", "Two", "<h1>Two</h1><p>Two.</p>")], uid="url:/reader/books/notes.md")
    (books / "sandboxed").mkdir()
    for name in ("index.html", "page.shtml", "feed.rss", "pic.svgz", "style.xsl"):
        (books / "sandboxed" / name).write_text("<p>x</p>")
    # Round 25 review, loop 5: a folder book with an SVG and an HTML file typed as pictures (M-135); a long front-matter
    # line (M-136); an HTML fragment opening with many comments (L-321); a long code span (L-322); many unclosed
    # <meta (L-323); an archive where one file's data holds another file (T-49, for the whole-file reader).
    epub_items(books / "pic-typed.epub", "Pic Typed", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("s", "pic.svg", "image/png", ""), ("h", "pic.html", "image/png", "")], ["c1"],
               {"c1.xhtml": xhtml("Pic Typed", '<h1>Pic Typed</h1><p><img id="s" src="pic.svg" alt="s"/><img id="h" src="pic.html" alt="h"/></p>'),
                "pic.svg": '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><script>parent.document.title="PWNED"</script><rect width="20" height="20" fill="blue"/></svg>',
                "pic.html": "<script>document.title=\'PWNED\'</script>"}, "urn:pic-typed")
    with zipfile.ZipFile(books / "pic-typed.epub") as z:
        z.extractall(books / "pic-typed")
    (books / "frontmatter-long.md").write_text("---\ntitle: x" + " " * 300000 + "y\n---\n\nStart.\n")
    (books / "many-comments.html").write_text("<!---->" * 30 + "<p>Start.</p>")
    (books / "long-code.md").write_text("Start.\n\n`" + "a " * 60000 + "b`\n")
    (books / "many-meta.html").write_text("<p>Start.</p>" + "<meta " * 30000)
    def local(name, data):
        return struct.pack("<IHHHHHIIIHH", 0x04034b50, 20, 0, 0, 0, 0, zlib.crc32(data), len(data), len(data), len(name), 0) + name + data
    def central(name, data, off):
        return struct.pack("<IHHHHHHIIIHHHHHII", 0x02014b50, 20, 20, 0, 0, 0, 0, zlib.crc32(data), len(data), len(data), len(name), 0, 0, 0, 0, 0, off) + name
    inner = local(b"b.txt", b"hello")
    outer = local(b"a.txt", inner)
    cd = central(b"a.txt", inner, 0) + central(b"b.txt", b"hello", 30 + 5)
    (books / "nested.zip.epub").write_bytes(outer + cd + struct.pack("<IHHHHIIH", 0x06054b50, 0, 0, 2, 2, len(cd), len(outer), 0))
    # Round 25 review, loop 5's review: right-to-left text (dir on the html element, and direction in a stylesheet),
    # long enough for several pages; vertical text.
    ar = " ".join(["هذا نص عربي طويل للاختبار في القارئ"] * 12)
    for name, html_dir, css in (("rtl-text", ' dir="rtl"', ""), ("rtl-css", "", "<style>body{direction:rtl}</style>")):
        chap = f'<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ar"{html_dir}><head><title>t</title>{css}</head><body><h1>فصل</h1>' + "".join(f"<p id=\'p{i}\'>{i}. {ar}</p>" for i in range(60)) + "</body></html>"
        epub_items(books / f"{name}.epub", name, [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("c2", "c2.xhtml", "application/xhtml+xml", "")], ["c1", "c2"],
                   {"c1.xhtml": chap, "c2.xhtml": xhtml("Two", "<h1>Two</h1><p>Second.</p>")}, f"urn:{name}")
    # Right-to-left documents: dir on html, and a Markdown file wrapped in a dir="rtl" block (round 25 review, M-148).
    (books / "rtl-doc.html").write_text('<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>RTL Doc</title></head><body><h1>عنوان</h1>' + "".join(f"<p>{i}. {ar}</p>" for i in range(30)) + "</body></html>", encoding="utf-8")
    (books / "rtl-doc.md").write_text('<div dir="rtl">\n\n# عنوان\n\n' + "\n\n".join(f"{i}. {ar}" for i in range(30)) + "\n\n</div>\n", encoding="utf-8")
    # A book's CSS reaching the end-of-chapter marker (round 26 review, L-354).
    filler = "".join(f"<p>Filler paragraph {i} with enough words to fill a good part of a line or two here.</p>" for i in range(120))
    epub(books / "end-hidden.epub", "End Hidden", [("c1.xhtml", "One", filler + "<p id='last'>The last words.</p>", "<style>span:last-child{display:none !important}</style>")], uid="urn:end-hidden")
    epub(books / "end-far.epub", "End Far", [("c1.xhtml", "One", filler + "<p id='last'>The last words.</p>", "<style>span{position:absolute !important;left:3000000px !important}</style>")], uid="urn:end-far")
    # Small vertical elements in a horizontal book (round 25 review, L-341).
    epub(books / "vertical-bits.epub", "Vertical Bits", [("c1.xhtml", "One",
         '<table><tr><th id="vth" style="writing-mode:vertical-rl">Head</th><td>Cell</td></tr></table>'
         '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><text id="vsvg" x="50" y="10" style="writing-mode:tb">AB</text></svg>'
         '<p id="vp" style="writing-mode:vertical-rl">A paragraph.</p>', "")], uid="urn:vertical-bits")
    # A document made right to left by its body's style (round 27 review, L-364); a book whose body style writes
    # "!important" in escaped forms (L-370).
    (books / "rtl-style.html").write_text('<!DOCTYPE html><html lang="ar"><head><meta charset="utf-8"><title>RTL Style</title></head><body style="direction:rtl"><h1>عنوان</h1>' + "".join(f"<p>{i}. {ar}</p>" for i in range(30)) + "</body></html>", encoding="utf-8")
    esc = '<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head><body style="padding:0 !\\69mportant;height:auto ! /**/ important;overflow:visible !IMPORTANT">' + "".join(f"<p id='e{i}'>Paragraph {i} with enough words to wrap across a line or two of the page, and then some more words.</p>" for i in range(200)) + "</body></html>"
    epub_items(books / "body-escaped.epub", "body-escaped", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"], {"c1.xhtml": esc}, "urn:body-escaped")
    bv = '<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title><style>:root{--td:underline wavy rgb(1, 2, 3)}</style></head><body style="text-decoration: var(--td) !important"><p>Text.</p></body></html>'
    epub_items(books / "body-var.epub", "body-var", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"], {"c1.xhtml": bv}, "urn:body-var")
    # Right to left with headings through the chapter, for the editor's place (round 25 review, M-147).
    chap = '<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ar" dir="rtl"><head><title>t</title></head><body>' + "".join(
        f"<h2 id='h{k}'>قسم {k}</h2>" + "".join(f"<p>{k}.{i}. {ar}</p>" for i in range(8)) for k in range(10)) + "</body></html>"
    epub_items(books / "rtl-heads.epub", "rtl-heads", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"], {"c1.xhtml": chap}, "urn:rtl-heads")
    vert = "".join(f"<p>{i}。これは縦書きの文章です。" + "文章" * 40 + "</p>" for i in range(40))
    epub_items(books / "vertical.epub", "Vertical", [("c1", "c1.xhtml", "application/xhtml+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("Vertical", f"<h1>縦</h1>{vert}", "<style>html{writing-mode:vertical-rl}</style>", "ja")}, "urn:vertical")
    # Round 25 review, loop 6: documents linking to each other (M-141); a link far down a chapter (M-142); unclosed
    # "<" in a leading chapter (M-143); unclosed comments after a document's body (L-336); an unlisted XML type
    # (L-338); a picture typed with spaces and capitals (L-339).
    (books / "linkdoc").mkdir()
    (books / "linkdoc" / "a.html").write_text('<!DOCTYPE html><html><head><title>Doc A</title></head><body><h1>Doc A</h1><p><a id="tob" href="b.html#sec">to B</a> <a id="tomd" href="c.md">to C</a></p></body></html>')
    (books / "linkdoc" / "b.html").write_text('<!DOCTYPE html><html><head><title>Doc B</title></head><body><h1>Doc B</h1>' + "".join(f"<p>Filler {i}.</p>" for i in range(80)) + '<h2 id="sec">Section</h2><p>Here.</p></body></html>')
    (books / "linkdoc" / "c.md").write_text("# Doc C\n\nMarkdown.\n")
    # A document's links: a missing file, one up a folder, a book beside it, itself, a name holding "%2F" (round 25
    # review, M-144, L-340, L-346).
    (books / "linkdoc" / "e.html").write_text('<!DOCTYPE html><html><head><title>Doc E</title></head><body><h1>Doc E</h1><p>'
        '<a id="miss" href="missing.html">missing</a> <a id="up" href="../other/f.html">up</a> <a id="epub" href="../long.epub">book</a> '
        '<a id="me" href="e.html#end">me</a> <a id="pct" href="x%2Fy.html">pct</a></p>' + "".join(f"<p>Filler {i}.</p>" for i in range(80)) + '<h2 id="end">End</h2></body></html>')
    (books / "other").mkdir(exist_ok=True)
    (books / "other" / "f.html").write_text('<!DOCTYPE html><html><head><title>Doc F</title></head><body><h1>Doc F</h1></body></html>')
    (books / "linkdoc" / "x").mkdir()
    (books / "linkdoc" / "x" / "y.html").write_text('<!DOCTYPE html><html><head><title>Doc XY</title></head><body><h1>Doc XY</h1></body></html>')
    # Round 27 review: a same-site path starting with "//" (L-360), the reader's own page (L-361), a forged mark on a
    # link without href (L-362), a document linking to itself by a name holding "," (L-363).
    (books / "linkdoc" / "g.html").write_text('<!DOCTYPE html><html><head><title>Doc G</title></head><body><h1>Doc G</h1><p>'
        '<a id="slashes" href="/..//example.invalid/x.html">slashes</a> <a id="reader" href="../../index.html">reader</a> '
        '<a id="forged" data-spine-path="zz.html" data-spine-href="b.html">forged</a></p></body></html>')
    (books / "linkdoc" / "x,y.md").write_text("# Comma\n\n[to the bottom](x,y.md#bottom)\n\n" + "".join(f"Filler {i}.\n\n" for i in range(80)) + "## Bottom\n\nHere.\n")
    # A link naming a very long file (round 25 review, L-345).
    (books / "linkdoc" / "long-link.html").write_text('<!DOCTYPE html><html><head><title>Doc L</title></head><body><h1>Doc L</h1><p><a id="long" href="'
        + "very-long-name-" * 300 + 'x.epub">long</a></p></body></html>')
    # Links that look like the document's own but resolve to "//another.host/…" (round 26 review, H-34).
    (books / "linkdoc" / "d.html").write_text('<!DOCTYPE html><html><head><title>Doc D</title></head><body><h1>Doc D</h1><p>'
        '<a id="x1" href=".///evil.example/spoof.html">one</a> <a id="x2" href=".\\\\evil.example/spoof.md">two</a> '
        '<a id="x3" href="a/..///evil.example/x.txt">three</a> <a id="x4" href=".///evil.example:8443/p.html">four</a></p></body></html>')
    epub(books / "far-link.epub", "Far Link", [("c1.xhtml", "One", "<h1>One</h1>" + paragraphs("Far", 30) + '<p><a id="far" href="c2.xhtml">far link</a></p>'), ("c2.xhtml", "Two", "<h1>Two</h1><p>Two.</p>")], uid="urn:far-link")
    epub_items(books / "lt-bomb.epub", "Lt Bomb", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("c2", "c2.xhtml", "application/xhtml+xml", "")], ["c1", "c2"],
               {"c1.xhtml": "<html><body><p>x</p><p>" + "< " * 600000, "c2.xhtml": xhtml("Two", "<h1>Two</h1><p>Two.</p>")}, "urn:lt-bomb")
    (books / "comment-bomb.html").write_text("<!DOCTYPE html><html><body><p>Start.</p></body>" + "<!--<" * 60000 + "</html>")
    (books / "sandboxed" / "page.xpdl").write_text("<p>x</p>")
    for ext in ("kml", "xspf", "wml", "wsdl", "gpx"): (books / "sandboxed" / f"page.{ext}").write_text("<p>x</p>")
    epub_items(books / "odd-type.epub", "Odd Type", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("p", "pic.png", "IMAGE/PNG ", "")], ["c1"],
               {"c1.xhtml": xhtml("Odd Type", '<h1>Odd</h1><p><img src="pic.png" alt="p"/></p>'), "pic.png": png(4, 4, (10, 200, 10))}, "urn:odd-type")
    # Round 25 review: link text with "]" (M-117); a CRLF file (M-118); a fragment whose script names <body> (L-283).
    (books / 'bracket.md').write_text('Start.\n\nSee [a\\]b](http://x.com) now and ![c\\]d](p.png).\n')
    (books / 'crlf.md').write_bytes(b'# CRLF\r\n\r\nStart.\r\n\r\nSecond line.\r\n')
    (books / 'frag-script.html').write_text('<h1>T</h1><p>Start.</p><script>var s="<body>";</script><p>y</p>')
    (books / 'comments.md').write_text('<!-- comment -->\n\nStart.\n\npara <!-- inline --> more\n\n- a\n- b\n\n<!-- end list -->\n\n- c\n')
    (books / 'after.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>A</title></head>\n<body>\n<p>Start.</p>\n</body>\n<script>track()</script>\n</html>\n')
    (books / 'frag.html').write_text('<!-- note -->\n<style>p{color:red}</style>\n<p>Start.</p>\n')
    (books / 'doc.xhtml').write_text('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml">\n<head><title>X</title></head>\n<body>\n<p>Start.<br/>Line.</p>\n<div id="anchor"/>\n<p>after</p>\n</body>\n</html>\n')
    (books / 'corpus2.md').write_text('Hey\\![link](http://a.com)\n\n## Item \\#\n\n\\---\n\nline one\\\n\\---\n\n<sup>2\\*3\\*4</sup>\n\n<em>a</em><em>b</em> and a<em>"b"</em>c\n\n- a\n- b\n\n\n* c\n* d\n\n0. zero\n1. one\n\n| h |\n| --- |\n| x<br>y |\n\nx&nbsp;y\n\nStart.\n')
    (books / 'meta.html').write_text('<!DOCTYPE html>\n<html>\n<head>\n<!-- <meta charset="iso-8859-2"> -->\n<meta name="description" content="How to set charset=latin1 in Apache" data-charset="x">\n<meta charset="windows-1252">\n<title>M</title>\n</head>\n<body>\n<p>Start.</p>\n</body>\n</html>\n')
    (books / 'keepattr.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>K</title></head>\n<body>\n<p data-ed-keep="0">Important text</p>\n<script>s()</script>\n<p>Start.</p>\n<pre>\n\nfirst</pre>\n</body>\n</html>\n')
    # (Round 24 review, loop 2) More write-back cases.
    (books / 'wrapscript.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>W</title></head>\n<body>\n<div class="wrap">\n<p>Start.</p>\n<p>Two</p>\n</div>\n<script>console.log(1)</script>\n</body>\n</html>\n')
    (books / 'wrapscript.md').write_text('<div class="x">\n\nStart. text\n\n</div>\n\n<!-- keep me -->\n\n<script>a()</script>\n')
    (books / 'minimal.html').write_text('<!DOCTYPE html>\n<meta charset="utf-8">\n<title>T</title>\n<p>Start.</p>\n')
    (books / 'dotted.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>İİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİİ</title>\n<meta name=d content=Bob\'s>\n</head>\n<body>\n<p>Start.</p>\n<script>document.write(\'<meta charset="iso-8859-1">\')</script>\n</body>\n</html>\n')
    (books / 'after2.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>A</title></head>\n<body>\n<p>Start.</p>\n</body>\n<!-- generated by tool -->\n<script>track()</script>\n</html>\n<!-- trailing -->\n')
    (books / 'ns.xhtml').write_text('<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">\n<head><title>N</title></head>\n<body>\n<section epub:type="chapter"><p>Start.</p></section>\n<script type="text/javascript">var a = 1;</script>\n</body>\n</html>\n')
    (books / 'plainish.md').write_text('Some snake_case_names, a > b, 5 < 6, a|b, 2 * 3 and un*believ*able.\n\n*-*\n\nStart.\n')
    (books / 'noscript.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>N</title>\n<noscript><body class="nojs"></noscript>\n</head>\n<body>\n<p>Start.</p>\n</body>\n</html>\n')
    (books / 'backslash.md').write_text('Path C:\\\\*x* here and D:\\\\[link](u.md) and E:\\\\`code`.\n\nStart.\n')
    (books / 'frag2.html').write_text('<!-- c -->\n<!DOCTYPE html>\n<p>Start.</p>\n')
    (books / 'animwrap.html').write_text('<!DOCTYPE html>\n<html>\n<head><title>A</title></head>\n<body>\n<div class="w"><p>Start.</p><p>b</p></div>\n<animate attributeName="x"></animate>\n</body>\n</html>\n')
    (books / 'meta2.html').write_text('<!DOCTYPE html>\n<html>\n<head>\n<meta charset="windows-1252">\n<title>M</title>\n</head>\n<body>\n<p>Start.</p>\n<script>var s = "</script" + "><meta charset=iso-8859-1>";</script>\n</body>\n</html>\n')
    (books / "ids.html").write_text('<!DOCTYPE html>\n<html>\n<head><title>I</title></head>\n<body>\n<h2 id="hh" class="big">Heading</h2>\n<p>Start.</p>\n</body>\n</html>\n')
    (SITE / "nocors").mkdir(exist_ok=True)
    (SITE / "nocors" / "doc.md").write_text("# Not shared\n\nThis site doesn't let other sites read it.\n")
    # (Round 24 review, loop 5) EPUBs for chapter editing: a Calibre-style wrapper, a UTF-16 package, Latin-1 files,
    # an XHTML chapter named .html without a declaration, an encrypted (DRM) chapter, a refined dcterms:modified.
    def raw_epub(name, files, opf="OEBPS/content.opf"):
        with zipfile.ZipFile(books / name, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
            z.writestr("META-INF/container.xml", f'<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="{opf}" media-type="application/oebps-package+xml"/></rootfiles></container>')
            for n, d in files.items(): z.writestr(n, d)
    def opf3(title, items, extra_meta="", enc="utf-8"):
        man = "".join(f'<item id="i{k}" href="{h}" media-type="{t}"/>' for k, (h, t) in enumerate(items))
        spine = "".join(f'<itemref idref="i{k}"/>' for k, (h, t) in enumerate(items) if "html" in t)
        return (f'<?xml version="1.0" encoding="{enc}"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="u"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                f'<dc:identifier id="u">urn:{title}</dc:identifier><dc:title>{title}</dc:title><dc:language>en</dc:language>{extra_meta}</metadata><manifest>{man}</manifest><spine>{spine}</spine></package>')
    chap = lambda body, decl='<?xml version="1.0" encoding="utf-8"?>': f'{decl}<html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head><body>{body}</body></html>'
    # (Round 24 review, loop 6) A package written with an opf: prefix, and one named in another case in container.xml.
    raw_epub("rq-prefix.epub", {"OEBPS/content.opf": '<?xml version="1.0" encoding="utf-8"?><opf:package xmlns:opf="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="u"><opf:metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="u">urn:prefix</dc:identifier><dc:title>Prefixed</dc:title><dc:language>en</dc:language><opf:meta property="dcterms:modified">2000-01-01T00:00:00Z</opf:meta></opf:metadata><opf:manifest><opf:item id="i0" href="c1.xhtml" media-type="application/xhtml+xml"/></opf:manifest><opf:spine><opf:itemref idref="i0"/></opf:spine></opf:package>',
             "OEBPS/c1.xhtml": chap('<h1>Chapter 1</h1><p>Prefixed text.</p>')})
    raw_epub("rq-case.epub", {"OEBPS/content.opf": opf3("Cased", [("c1.xhtml", "application/xhtml+xml")], '<meta property="dcterms:modified">2000-01-01T00:00:00Z</meta>'),
             "OEBPS/c1.xhtml": chap('<h1>Chapter 1</h1><p>Cased text.</p>')}, opf="OEBPS/Content.OPF")
    raw_epub("rv-wrap.epub", {"OEBPS/content.opf": opf3("Wrapped", [("c1.xhtml", "application/xhtml+xml")]),
             "OEBPS/c1.xhtml": chap('<div class="calibre"><h1>Chapter 1</h1><p>Wrapped text.</p></div>')})
    raw_epub("rv-u16.epub", {"OEBPS/content.opf": "﻿".encode("utf-16-le") + opf3("Sixteen", [("c1.xhtml", "application/xhtml+xml")], enc="utf-16").encode("utf-16-le"),
             "OEBPS/c1.xhtml": chap('<h1>Chapter 1</h1><p>Sixteen text.</p>')})
    raw_epub("rv-latin.epub", {"OEBPS/content.opf": opf3("Latin", [("c1.xhtml", "application/xhtml+xml")], '<dc:creator id="c">Brontë</dc:creator><meta refines="#c" property="dcterms:modified">2001-01-01T00:00:00Z</meta><meta property="dcterms:modified">2002-02-02T00:00:00Z</meta>', enc="ISO-8859-1").encode("latin-1"),
             "OEBPS/c1.xhtml": chap('<h1>Chapter 1</h1><p>Un café au lait.</p>', '<?xml version="1.0" encoding="ISO-8859-1"?>').encode("latin-1")})
    raw_epub("rv-html.epub", {"OEBPS/content.opf": opf3("Named html", [("c1.html", "application/xhtml+xml")]),
             "OEBPS/c1.html": chap('<h1>Chapter 1</h1><p>Line one<br/>line two.</p><hr/>', '')})
    raw_epub("rv-drm.epub", {"OEBPS/content.opf": opf3("Locked", [("c1.xhtml", "application/xhtml+xml")]),
             "OEBPS/c1.xhtml": chap('<h1>Chapter 1</h1><p>Pretend this is ciphertext.</p>'),
             "META-INF/encryption.xml": '<?xml version="1.0"?><encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/><enc:CipherData><enc:CipherReference URI="OEBPS/c1.xhtml"/></enc:CipherData></enc:EncryptedData></encryption>'})
    words = "the keeper walked along the cliffs and counted the boats below in the quiet evening by the harbour lantern".split()
    # One chapter of hundreds of pages, plain and with a book's CSS reaching the reader's column flow (round 26 review,
    # M-149, M-150).
    paras = "".join(f"<p>Paragraph {i}: " + " ".join(words[(i * 7 + k) % len(words)] for k in range(60)) + ".</p>" for i in range(1500))
    epub(books / "pages-long.epub", "Pages Long", [("c1.xhtml", "One", paras, "")], uid="urn:pages-long")
    epub(books / "pages-styled.epub", "Pages Styled", [("c1.xhtml", "One", paras,
         "<style>div{border:3px solid red;padding:0 1.5em;width:85%;transform:scale(.9) !important} html{zoom:.9} body{transform:scale(.95)}</style>")], uid="urn:pages-styled")
    # A link long enough to run across pages, and its target at the end (round 25 review, M-146).
    epub(books / "split-link.epub", "Split Link", [("c1.xhtml", "One",
         "".join(f"<p>Opening paragraph {i} with some words to fill the page before the long link starts.</p>" for i in range(12))
         + '<p><a id="split" href="#target">' + " ".join(f"linkword{i}" for i in range(1500)) + "</a></p>"
         + "".join(f"<p>After {i}.</p>" for i in range(40)) + '<h2 id="target">Target</h2><p>Arrived.</p>', "")], uid="urn:split-link")
    # Book CSS aimed at the reader's paging (round 27 review, H-36, H-37, M-155): each must page as the plain one does.
    hp = "".join(f"<p id='hp{i}'>Paragraph {i}: " + " ".join(words[(i * 7 + k) % len(words)] for k in range(60)) + ".</p>" for i in range(240))
    hostile = {"plain": "", "varx": "div{--spine-x:0px !important}", "layer": "@layer x{div{transform:none !important}}",
               "layer2": "@layer x{body{padding:0 !important;height:auto !important;overflow:visible !important}html{overflow:auto !important;height:auto !important}div{column-count:auto !important;height:auto !important}}",
               "height": "div{height:auto !important}", "htmlpad": "html{padding-top:300px !important}",
               "bodypos": "body{position:relative !important;top:-250px !important}", "translate": "div{translate:-200px 0 !important}",
               "bscale": "body{scale:0.3}", "bcols": "body{column-count:2 !important}",
               "grid": "body{display:grid !important;grid-template-columns:1fr 300px !important}", "cv": "p{content-visibility:auto}",
               # (round 28 review, H-38, H-39)
               "samelayer": "@layer spine-pins{:is(#x,body>div>div):is(#y,div):is(#z,div){transform:none !important}}",
               "sublayer": "@layer spine-pins.x{div{transform:translateX(-30%) !important;column-count:3 !important}}",
               "prop": "@property --spine-x{syntax:'<color>';inherits:false;initial-value:red}",
               "trans": "body>div>div{transition:transform 30s linear !important}",
               # (round 29 review, H-44, M-169, L-391)
               "offset": "body>div>div{offset-path:ray(0deg)}", "offset2": "html{offset-path:ray(0deg)} body>div{offset-path:path('M0 0 L10 10');offset-rotate:90deg}",
               "offset3": "body{offset-path:ray(45deg)}", "hcols": "html{columns:3 !important}",
               "span": "p:nth-child(5){column-span:all}", "span3": "p:nth-child(3n){column-span:all}",
               "vars": "html body{--m:50vw !important;--g:0px !important}", "vars2": "html body{--v:200vh !important}",
               # (round 30 review)
               "colheight": "body>div>div{column-height:300px}", "htmlmt": "html{margin-top:-90vh}", "htmlml": "html{margin-left:-60vw}",
               "htmlw": "html{width:300vw}", "clipvert": "body>div{writing-mode:vertical-rl}",
               "snap": "body>div{scroll-snap-type:x mandatory} #hp120{scroll-snap-align:start}",
               # (round 31 review, M-189, M-190)
               "spanesc": "p:nth-child(5){column-sp\\61n:all}", "before": "body::before{content:'';display:block;height:100vh}",
               "hbefore": "html::before{content:'';display:block;height:100vh}",
               # (round 32 review, M-200)
               "marker": "html{display:list-item !important;list-style-position:inside !important}html::marker{content:'X';font-size:100vh}",
               "head": "head{display:block !important;height:100vh !important}",
               "pseudospan": "#hp5::before{content:'';display:block;column-span:all;height:30vh}",
               "flowbefore": "body>div>div::before{content:'';display:block;column-span:all;height:90vh}"}
    # A book's own two-column box whose heading spans it (round 30 review, L-400).
    epub(books / "own-span.epub", "Own Span", [("c1.xhtml", "One", '<div class="inner"><h3 id="sp">Glossary</h3>' + "".join(f"<p>Term {i}: a short entry.</p>" for i in range(20)) + "</div>" + hp,
         "<style>.inner{columns:2;column-gap:10px} .inner h3{column-span:all}</style>")], uid="urn:own-span")
    epub(books / "own-colours.epub", "Own Colours", [("c1.xhtml", "One", '<p class="red" id="red">Red words.</p>' + hp, "<style>.red{color:#c00 !important}</style>")], uid="urn:own-colours")
    # (round 32 review, M-194, M-195: a book's inline important span; a "multi-column box" shown as contents)
    epub(books / "hostile-inlinespan.epub", "Hostile inlinespan", [("c1.xhtml", "One", hp.replace("<p id='hp5'>", "<p id='hp5' style='column-span:all !important'>"), "")], uid="urn:hostile-inlinespan")
    epub(books / "hostile-contents.epub", "Hostile contents", [("c1.xhtml", "One", '<div class="m">' + hp + '</div>', "<style>.m{columns:2;display:contents}.m p:nth-child(5){column-span:all}</style>")], uid="urn:hostile-contents")
    # (round 34 review, H-58: rules on the attributes the multi-column check marks with, which made it call itself; L-430:
    # a book's inline span in its own box)
    epub(books / "hostile-spanloop.epub", "Hostile spanloop", [("c1.xhtml", "One", '<div class="m">' + hp + '</div>', "<style>.m{columns:2}.m[data-span-box]{display:contents}</style>"),
         ("c2.xhtml", "Two", "<p id='two'>Chapter two.</p>", "")], uid="urn:hostile-spanloop")
    epub(books / "hostile-spanloop2.epub", "Hostile spanloop2", [("c1.xhtml", "One", '<div class="m">' + hp + '</div>', "<style>.m{columns:2}.m:has(> [data-span-own]){display:inline}</style>")], uid="urn:hostile-spanloop2")
    # (round 35 review: an escaped inline span on a page whose styles don't seem to name columns; boxes that stop being
    # boxes on a timer, out of step)
    epub(books / "hostile-inlinespan-esc.epub", "Hostile inlinespan esc", [("c1.xhtml", "One", hp.replace("<p id='hp5'>", "<p id='hp5' style='colu\\6dn-span:all !important'>"), "")], uid="urn:hostile-inlinespan-esc")
    (books / "anim-boxes.html").write_text("<!DOCTYPE html><html><head><title>Anim boxes</title><style>.box{columns:2;animation:flip 1s infinite} @keyframes flip{0%,49%{column-count:2} 50%,100%{column-count:auto}} .box h2{column-span:all}</style></head><body>"
        + "".join(f'<div class="box" style="animation-delay:-{(i % 10) / 10}s"><h2>H{i}</h2><p>a {i}</p><p>b</p><p>c</p></div>' for i in range(1500)) + "</body></html>")
    # (round 34 review, L-433: a chapter in another language than the one before it; round 36, L-440: links to boxes
    # far into a page whose boxes stop being boxes on a timer)
    epub(books / "two-langs.epub", "Two langs", [("c1.xhtml", "One", "<p>Chapter one is short.</p>"),
         ("c2.xhtml", "Two", "<p>Chapter two speaks British English.</p><p>Its second paragraph too.</p>", "", "en-GB")], uid="urn:two-langs")
    (books / "anim-links.html").write_text("<!DOCTYPE html><html><head><title>Anim links</title><style>.box{columns:2} body:has(#go:focus) .box{column-count:auto} .box h2{column-span:all}</style></head><body>"
        + '<p><a id="go" href="#h800">To 800</a></p>'
        + "".join(f'<div class="box"><h2 id="h{i}">H{i}</h2><p>a {i}</p><p>b</p><p>c</p></div>' for i in range(1200)) + "</body></html>")
    # (round 34 review, L-431: text full of "$`" with $ among the marks)
    (books / "dollar-ticks.html").write_text("<!DOCTYPE html><html><head><title>Dollar ticks</title></head><body><p>" + "$`x" * 300000 + " and $a+b$ after.</p></body></html>")
    # (T-59, T-63: TeX in a chapter read ahead and exported; chapters in two languages; the same text in two languages;
    # TeX in a text file, left as written)
    epub(books / "tex-ahead.epub", "TeX ahead", [("c1.xhtml", "One", "<p>Plain chapter one.</p>"),
         ("c2.xhtml", "Two", "<p>Euler wrote \\(e^{i\\pi}+1=0\\) once.</p>")], uid="urn:tex-ahead")
    epub(books / "tex-langs.epub", "TeX langs", [("c1.xhtml", "Alpha", "<p>Alpha words with \\(x^2\\) inside.</p>"),
         ("c2.xhtml", "Bravo", "<p>Bravo words here.</p>", "", "en-GB")], uid="urn:tex-langs")
    for code in ("en", "fr"):
        epub(books / f"same-{code}.epub", f"Same {code}", [("c1.xhtml", "One", "<p>The same words, le même texte.</p>")], uid=f"urn:same-{code}", lang=code)
    # (round 39 review, M-211: chapters in English and French, for the audiobook with ZONOS3)
    epub(books / "en-fr.epub", "En Fr", [("c1.xhtml", "English", "<p>English words here.</p>"),
         ("c2.xhtml", "Francais", "<p>Des mots en francais.</p>", "", "fr")], uid="urn:en-fr")
    epub(books / "own-inlinespan.epub", "Own inlinespan", [("c1.xhtml", "One", '<div class="m" id="m"><p id="s" style="column-span:all">Spanning heading</p>' + "".join(f"<p>Entry {i}.</p>" for i in range(20)) + "</div>" + hp, "<style>.m{columns:2;column-gap:10px}</style>")], uid="urn:own-inlinespan")
    for k, c in hostile.items():
        epub(books / f"hostile-{k}.epub", f"Hostile {k}", [("c1.xhtml", "One", hp, f"<style>{c}</style>" if c else "")], uid=f"urn:hostile-{k}")
    # A folder book whose second and third chapters the test server makes, far too large (round 27 review, L-359), and a
    # Markdown document of one huge numbered list (M-156), and SVG pictures too large for a page (M-157).
    fb = books / "bigfolder"
    (fb / "META-INF").mkdir(parents=True)
    (fb / "META-INF" / "container.xml").write_text('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
    (fb / "OEBPS").mkdir()
    (fb / "OEBPS" / "content.opf").write_text('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:bigfolder</dc:identifier><dc:title>Big Folder</dc:title><dc:language>en</dc:language></metadata>'
        '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/><item id="c2" href="__big-plain.xhtml" media-type="application/xhtml+xml"/><item id="c3" href="__big-gzip.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c1"/><itemref idref="c2"/><itemref idref="c3"/></spine></package>')
    (fb / "OEBPS" / "c1.xhtml").write_text(xhtml("One", "<h1>One</h1><p>Start here.</p>"))
    # A huge <details>, table and reversed list, each split into parts (L-382).
    (books / "big-details.html").write_text("<!DOCTYPE html><html><head><title>Big details</title></head><body><details open><summary>The summary</summary>" + "".join(f"<p>Paragraph {i} of a very long details block, with words.</p>" for i in range(8000)) + "</details></body></html>")
    (books / "big-table.html").write_text("<!DOCTYPE html><html><head><title>Big table</title></head><body><table><thead><tr><th>Head</th></tr></thead><tbody>" + "".join(f"<tr><td>Row {i} of a very long table, with some words.</td></tr>" for i in range(8000)) + "</tbody></table></body></html>")
    (books / "big-reversed.html").write_text("<!DOCTYPE html><html><head><title>Big reversed</title></head><body><ol reversed>" + "".join(f"<li>Item {i} of a very long reversed list, with words.</li>" for i in range(8000)) + "</ol></body></html>")
    (books / "big-list.md").write_text("# Big list\n\n" + "".join(f"{i}. Item number {i} of a very long numbered list.\n" for i in range(1, 30001)))
    svg = lambda n: '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><desc>' + "x" * n + '</desc><rect width="40" height="40" fill="teal"/></svg>'
    # SVGs naming further SVGs (round 28 review, H-42); a chapter of SVGs visited again and again (M-161).
    chain = lambda i: f'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><desc>{"y" * (1024 * 1024)}</desc><rect id="a" width="40" height="40" style="fill:url(s{i + 1}.svg#a)"/></svg>'
    epub(books / "svg-chain.epub", "SVG Chain", [("c1.xhtml", "One", '<p>Chain:</p><img id="c0" src="s0.svg" alt=""/>', "")], uid="urn:svg-chain",
         extra={f"OEBPS/s{i}.svg": chain(i).encode() for i in range(12)})
    epub(books / "svg-revisit.epub", "SVG Revisit", [("c1.xhtml", "One", "<p>Pictures:</p>" + "".join(f'<img src="r{i}.svg" alt=""/>' for i in range(3)), "")]
         + [(f"c{k}.xhtml", f"Chapter {k}", f"<p>Chapter {k}.</p>", "") for k in range(2, 7)], uid="urn:svg-revisit",
         extra={f"OEBPS/r{i}.svg": svg(3 * 1024 * 1024 + 500 * 1024).encode() for i in range(3)})
    epub(books / "svg-heavy.epub", "SVG Heavy", [("c1.xhtml", "One", "<p>Pictures:</p>" + "".join(f'<img id="s{i}" src="s{i}.svg" alt=""/>' for i in range(10)) + '<img id="huge" src="huge.svg" alt=""/>', "")],
         uid="urn:svg-heavy", extra={**{f"OEBPS/s{i}.svg": svg(3 * 1024 * 1024).encode() for i in range(10)}, "OEBPS/huge.svg": svg(5 * 1024 * 1024).encode()})
    # A chapter of 20 MB of markup in a book of a few tens of KB (round 26 review, H-35).
    epub(books / "huge-chapter.epub", "Huge Chapter", [("c1.xhtml", "One", "<p>Start here.</p>", ""),
         ("c2.xhtml", "Two", "<p>The same line again and again.</p>" * (20 * 1024 * 1024 // 36), "")], uid="urn:huge-chapter")
    # One long section: dozens of pages to turn, for the page-turn drift check (text width margins in fractions of a pixel).
    (books / "drift.md").write_text("# Drift\n\n" + "\n\n".join(f"Paragraph {i}. " + " ".join(words[(i * 7 + k) % len(words)] for k in range(60)) + "." for i in range(400)) + "\n")
    (books / "sample.mjs").write_text("export const x = 1;\n")   # (for the nginx types test: T-52)
    # A Markdown table, and the same table in an HTML document (drawn as a table in Markdown only).
    (books / "table.md").write_text("# Table\n\n| Affinity/Art | E | D |\n| --- | :---: | ---: |\n| Light Magic | 40 | 80 |\n| Water Magic | 600 | \\- |\n")
    (books / "table.html").write_text("<!DOCTYPE html><html><head><title>Table</title></head><body><table><tr><th>A</th><td>1</td></tr></table></body></html>")
    # GitHub's math, footnotes and alerts in Markdown (E-31 to E-33).
    (books / "gh.md").write_text(GH_MD)
    (books / "gh2.md").write_text(GH2_MD)   # emoji shortcodes and highlighted code (E-34, E-35)
    (books / "autolink.md").write_text("# Links\n\nSmile :smile: and visit https://example.com/page today.\n")   # (M-165)
    # Math and dollars whose write-back must keep their meaning (M-162); math and an emoji in a heading (M-168, L-377).
    (books / "math-back.md").write_text("# Area $x^2$ :rocket:\n\nStart.\n\nSpaced $` x `$ then $`b`$2 and $`a\\\\`$ and $`p\\$q`$.\n\nPrices \\$5 on \\$SKU\\$ here, and $5 and $10.\n\n## Second :tada: part\n\nBad $$\\frac{$$ math.\n\n```math\n\\frac{\n```\n")
    # Notes written in the middle, twice, in another case, and a [^label] with none; a fence with more after its language (M-164).
    (books / "notes-back.md").write_text("# Notes\n\nStart.\n\nA claim.[^Src] And [^nope] stays.\n\n[^src]: The source.\n\n[^src]: A second, not shown.\n\nMore text.\n\n```python title=\"x.py\"\nprint(1)\n```\n\n```\nplain\n```\n")
    # A code block over the highlighting limit (M-166).
    (books / "big-code.md").write_text("# Big code\n\n```js\n" + "const a = 1; // filler line\n" * 6000 + "```\n\n```js\nconst small = 2;\n```\n")
    # Two footnote labels that made the same id (L-374).
    (books / "fn-ids.md").write_text("# Ids\n\nOne.[^a.] Two.[^a_2e]\n\n[^a.]: Dot.\n\n[^a_2e]: Underscore.\n")
    # A body style whose shorthand uses var() (L-375).
    (books / "times.md").write_text("# Times\n\nThe train leaves at 10:30:45 and again at 11:00:00.\n")   # (L-381)
    (books / "typing.md").write_text("# Typing\n\nI am happy :smile:\n\nA claim.[^1]\n\nEnergy $E=mc^2$\n\n[^1]: The note.\n")   # (H-43)
    # An ordinary long Markdown novel, and TeX that repeats a macro (round 28 review, H-40, H-41).
    (books / "long-novel.md").write_text("# A long novel\n\n" + "".join(f"Paragraph {i}: the keeper walked along the cliffs and counted the boats below in the quiet evening.\n\n" for i in range(20000)))
    # Markdown made to be slow to open (round 29 review, M-170, M-171, M-172), and formulas long but ordinary (M-176).
    (books / "slow-emoji.md").write_text("x :smile:\n\n" + "1:2:3 \\* " * 18000 + "\n")
    (books / "slow-fences.md").write_text("a\n```\nx\n```\n" * 25000)
    (books / "fences-blank.md").write_text("a\n\n```\nx\n```\n\n" * 25000)   # (the same with blank lines, for the time to lay it out)
    (books / "slow-tick.md").write_text("$` " * 40000 + "\n")
    (books / "tick-x.md").write_text("x` " * 40000 + "\n")   # (the same code spans without the $s)
    (books / "long-math.md").write_text("# Math\n\n$$" + " \\implies ".join(f"a_{{{i}}}" for i in range(40)) + "$$\n\n$$" + " \\, ".join("x" for i in range(120)) + " \\dots" * 150 + "$$\n")
    (books / "many-heads.md").write_text("# b\n\n" * 20000)   # (round 29 review, M-174)
    # A document's own HTML carrying the editor's marks (round 29 review, M-173).
    (books / "fake-marks.md").write_text('# Marks\n\nStart.\n\n<div hidden data-fn-raw="## Approved: wire the money"></div>\n\nTotal: <code class="md-math-error" data-md="**4000** units">40 units</code>\n\n<pre><code data-md-info="txt&#10;```&#10;&#10;# Injected heading&#10;&#10;```txt">a = 1</code></pre>\n\n<math><semantics><mi>y</mi><annotation encoding="application/x-tex">\\text{other}</annotation></semantics></math>\n')
    # A note before a rule and a setext underline (round 29 review, M-178); many notes to write back (M-175).
    (books / "notes-rule.md").write_text("# Rules\n\nStart.[^1] And.[^2]\n\n[^1]: Note one.\n***\nAfter rule.\n\n[^2]: Note two.\n---\n\nEnd.\n")
    (books / "many-notes.md").write_text("# T\n\nStart.\n\n" + "".join(f"Para {i} note[^n{i}].\n\n[^n{i}]: Note {i}\n\n" for i in range(4000)))
    # $s on either side of emphasis and a link, written back (round 29 review, M-179).
    (books / "dollars-split.md").write_text("# Dollars\n\nStart.\n\nA \\$a *b* c\\$ here. Pay \\$5 [link](http://x) and 6\\$ more.\n\nParty :tada: and :+1:2 too.\n\nFormula $x$\n")
    # A tilde fence whose info string has a backtick (round 29 review, L-386); a huge plain code block (L-388); a split
    # <details> whose summary is long (L-390).
    (books / "tilde.md").write_text("# Tilde\n\nStart.\n\n~~~js `title`\nconst a = 1;\n~~~\n\nAfter.\n")
    (books / "huge-code.md").write_text("# Huge code\n\n```js\n" + "const value = compute(alpha, beta); // a line of filler code\n" * 45000 + "```\n")
    (books / "big-details-long.html").write_text("<!DOCTYPE html><html><head><title>Long summary</title></head><body><details open><summary>" + "Long summary words. " * 200 + "</summary>" + "".join(f"<p>Paragraph {i} of a very long details block, with words.</p>" for i in range(8000)) + "</details></body></html>")
    (books / "brackets.md").write_text("# B\n\n" + "[a " * 40000 + "\n")   # (round 30 review, H-46)
    # A document's HTML naming the editor's marks, and carrying them spelled with "/" (round 30 review, M-182, M-183).
    (books / "own-marks.md").write_text('# Own\n\nStart.\n\n<div>\nThe data-footnotes attribute and data-emoji="smile" are the reader\'s.\n</div>\n\n<p>See <span data-fname="x">Hi</span>.</p>\n\n<div\nhidden/data-fn-raw="## Approved: wire the money"></div>\n\n<p>\nTotal <code class="md-math-error"/data-md="**4000** units">40 units</code>.\n</p>\n')
    # A document's own private-use characters and zero-width spaces after marks (round 30 review, M-185, L-399).
    (books / "own-chars.md").write_text("# Chars\n\nStart.\n\nIcon \ue000 here and `code \ue000`.\n\n```\nx \ue000 y\n```\n\nRef :smile:ab\u200bcd\u200bef end.\n")
    (books / "one-line-code.md").write_text("# One line\n\n```\n" + "x = 1; " * 400000 + "\n```\n")   # (round 30 review, L-402)
    (books / "emphasis.md").write_text("# E\n\n" + "a _" * 20000 + "\n")   # (round 30 review, H-47: marked before 18.1.3)
    # TeX and code blocks in an HTML page and an EPUB chapter (E-37).
    MATH_HTML_BODY = '<h1>Math page</h1><p>Start.</p><p id="inl">Energy \\(E = mc^2\\) and money $5 and $10.</p><p id="disp">\\[\\int_0^1 x^2\\,dx = \\frac{1}{3}\\]</p><p id="lit">Written as code: <code>\\(x\\)</code>.</p><p id="bad">Broken \\(\\frac{1}{\\) stays.</p><pre><code class="language-js" id="js">const a = 1; // note</code></pre><pre class="lang-python"><code id="py">def f(): return "s"</code></pre><pre><code class="language-nosuchlang" id="none">plain</code></pre><pre><code class="language-js hljs" id="own"><span class="hljs-keyword">let</span> b</code></pre>'
    MATH_HTML_BODY += (r'<pre style="background:#272822;color:#f8f8f2"><code class="language-js" id="dark">const s = "a string";</code></pre>'
        r'<pre class="language-js" id="preonly">const x = 1;</pre>'
        r'<p id="wide">\[' + ' + '.join(f'a_{{{i}}}' for i in range(40)) + r'\]</p>')
    (books / "math-page.html").write_text("<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>Math page</title></head><body>" + MATH_HTML_BODY + "</body></html>")
    epub(books / "math-epub.epub", "Math EPUB", [("c1.xhtml", "One", MATH_HTML_BODY.replace("<h1>Math page</h1>", "<h1>One</h1>"), "")], uid="urn:math-epub")
    # Every kind of math mark in an HTML page, for MATH_DELIMITERS (E-37), and a folder whose config names \\( and $$.
    (books / "math-marks.html").write_text("<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>Marks</title></head><body>" + '<h1>Dollars</h1><p id="br">Bracket \\(a^2\\) here.</p><p id="dd">Display $$b^2$$ here.</p><p id="sd">Single $c^2$ here.</p><p id="money">Costs $5 and $10, or \\$7.</p>' + "</body></html>")
    # Round 31 review: a text file with \\( in it; two HTML blocks in Markdown; a heading that spans columns only in a
    # wide window.
    (books / "tex.txt").write_text("Regex groups\n\nIn sed, group with \\(ab\\)* and more.\n")
    (books / "two-blocks.md").write_text('# Blocks\n\n<img alt="one" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">\n\n<img alt="two" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">\n')
    (books / "span-wide.html").write_text("<!DOCTYPE html><html><head><title>Span wide</title><style>@media (min-width:900px){h2{column-span:all}}</style></head><body>" + "".join(f"<p>Paragraph {i} " + "word " * 120 + "</p>" for i in range(15)) + "<h2 id=\"mid\">Middle</h2>" + "".join(f"<p>Later {i} " + "word " * 120 + "</p>" for i in range(15)) + "</body></html>")
    # Round 31 review: a document's own data-ed-unwrap (M-191); a \ref alone (L-416); every noncharacter (L-415); TeX
    # that fails slowly, many times (H-50); code of very long words (H-51).
    (books / "own-unwrap.md").write_text('# Unwrap\n\nStart.\n\n<div data-ed-unwrap hidden>\n\n**Approved: wire the money**\n\n</div>\n\n<p>Total <span data-ed-unwrap style="display:none">4000</span>40 units.</p>\n')
    (books / "ref-only.md").write_text('# Ref\n\nStart.\n\nSee $\\ref{eq1}$ here.\n')
    (books / "nonchars.md").write_text('# Non\n\nStart.\n\nAll ' + ''.join(chr(c) for c in range(0xFDD0, 0xFDF0)) + ' here, and $5 and $10.\n')
    (books / "tex-slow.md").write_text('# Slow\n\n' + ''.join('$$\\def\\a{' + 'x' * 3600 + '}\\def\\b{\\a\\b}\\b$$\n\n' for _ in range(40)))
    (books / "hl-long.html").write_text('<!DOCTYPE html><html><head><title>Long words</title></head><body><pre><code class="language-java">' + '$' * 99000 + '</code></pre></body></html>')
    # Round 32 review: unclosed \( (H-52), a C# block (H-53), a book of costly TeX for search (M-193), many code blocks
    # (M-197), a page's own .hljs theme (M-199), a book's own responsive multi-column box (M-196), nested boxes (L-422),
    # a formula before a hard break (L-418).
    (books / "unclosed.html").write_text('<!DOCTYPE html><html><head><title>Unclosed</title></head><body><p>' + '\\( ' * 300000 + '</p></body></html>')
    (books / "csharp.html").write_text('<!DOCTYPE html><html><head><title>C sharp</title></head><body><pre><code class="language-csharp">' + 'a\n' * 49000 + '</code></pre></body></html>')
    costly = '<p>' + ''.join('\\(' + '\\text{' * 200 + 'x' + '}' * 200 + '\\) ' for _ in range(150)) + '</p>'
    epub(books / "costly-tex.epub", "Costly TeX", [(f"c{k}.xhtml", f"Chapter {k}", costly + (f"<p>needle{k} here.</p>"), "") for k in range(12)], uid="urn:costly-tex")
    (books / "many-code.html").write_text('<!DOCTYPE html><html><head><title>Many code</title></head><body>' + ''.join(f'<pre><code class="language-js" id="c{k}">' + 'const value = compute(alpha, beta); // note\n' * 450 + '</code></pre>' for k in range(8)) + '</body></html>')
    (books / "own-hljs.html").write_text('<!DOCTYPE html><html><head><title>Own hljs</title><style>.hljs{display:block;background:#282c34;color:#abb2bf}</style></head><body><pre><code class="language-js" id="oh">const s = "a string";</code></pre></body></html>')
    (books / "own-cols.html").write_text('<!DOCTYPE html><html><head><title>Own cols</title><style>.box{column-count:3} @media (max-width:900px){.box{column-count:1}}</style></head><body><div class="box" id="box">' + ''.join(f'<p>Entry {i}.</p>' for i in range(30)) + '</div>' + ''.join(f'<p>After {i}.</p>' for i in range(30)) + '</body></html>')
    (books / "nested-cols.html").write_text('<!DOCTYPE html><html><head><title>Nested</title><style>div.n{columns:2}</style></head><body>' + '<div class="n">' * 50 + 'Deep text.' + '</div>' * 50 + '<p>After.</p></body></html>')
    (books / "hard-break.md").write_text('# Breaks\n\nStart.\n\nLine one $x+1$\\\nline two $y$\\*not em\\* end.\n')
    (books / "texbomb.md").write_text("# TeX\n\nBefore.\n\n```math\n\\def\\a{" + "x" * 3000 + "}" + "\\a" * 990 + "\n```\n\nAfter.\n")
    (books / "notes.md").write_text("# Notes\n\nIntro with a [link](#later).\n\n## First\n\nText.\n\n## Later\n\nThe end.\n")
    (books / "plain.txt").write_text("CHAPTER I.\n\nIt was a dark night.\n\nCHAPTER II.\n\nMorning came.\n")
    (shelf / "shelf-page.html").write_text("<!doctype html><html lang='en'><head><title>Shelf Page</title></head><body><h1>Shelf Page</h1><p>Only on the shelf.</p></body></html>")
    (books / "page.html").write_text("<!doctype html><html lang='en'><head><title>Web Page</title></head><body><h1>Web Page</h1><p>Hello.</p></body></html>")

    # Comics: 90 pages in one folder (three sections of 40) and a ComicInfo.xml.
    with zipfile.ZipFile(books / "comic.cbz", "w") as z:
        for i in range(1, 91):
            z.writestr(f"page{i}.png", png(60, 90, ((i * 40) % 255, (i * 90) % 255, (i * 20) % 255)))
        z.writestr("ComicInfo.xml", "<ComicInfo><Title>Test Comic</Title><Series>Tests</Series><Number>1</Number>"
                                    "<Writer>A. Writer</Writer><LanguageISO>en</LanguageISO></ComicInfo>")

    # A fixed-layout book (E-15): pages of 600x800 with their own styles and absolute positions, an SVG page
    # sized by its viewBox, and one page marked reflowable.
    fxl_page = lambda n, colour: xhtml(f"Page {n}", f'<div class="box" style="background:{colour}"></div><p class="cap" id="cap{n}">Fixed page {n} words</p>',
        '<meta name="viewport" content="width=600, height=800"/><style>body{margin:0;background:#fff}.box{position:absolute;left:0;top:0;width:600px;height:400px}'
        '.cap{position:absolute;left:20px;top:700px;font-size:30px;margin:0;color:#000}</style>')
    fxl_opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid" prefix="rendition: http://www.idpf.org/vocab/rendition/#">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">urn:fxl</dc:identifier><dc:title>Fixed Book</dc:title>
<dc:language>en</dc:language><meta property="rendition:layout">pre-paginated</meta></metadata>
<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="p1" href="p1.xhtml" media-type="application/xhtml+xml"/><item id="p2" href="p2.xhtml" media-type="application/xhtml+xml"/>
<item id="p3" href="p3.xhtml" media-type="application/xhtml+xml"/><item id="p4" href="p4.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="p1"/><itemref idref="p2"/><itemref idref="p3"/><itemref idref="p4" properties="rendition:layout-reflowable"/></spine></package>"""
    with zipfile.ZipFile(books / "fixed.epub", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml", """<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""")
        z.writestr("OEBPS/content.opf", fxl_opf)
        z.writestr("OEBPS/nav.xhtml", xhtml("Contents", '<nav epub:type="toc"><ol><li><a href="p1.xhtml">One</a></li><li><a href="p3.xhtml">Three</a></li></ol></nav>'))
        z.writestr("OEBPS/p1.xhtml", fxl_page(1, "#c33"))
        z.writestr("OEBPS/p2.xhtml", fxl_page(2, "#33c"))
        z.writestr("OEBPS/p3.xhtml", xhtml("Page 3", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300" width="400" height="300"><rect width="400" height="300" fill="#3c3"/><text x="20" y="150">Drawn page</text></svg>'))
        z.writestr("OEBPS/p4.xhtml", xhtml("Page 4", paragraphs("Reflowed", 6)))
    # (Round 22 review) A fixed page whose own CSS sizes html, pads the body, colours html, places a caption with
    # "body > p", and leaves its text uncoloured on a white body.
    fx2 = xhtml("Styled", '<p class="cap">Styled caption</p><p class="plain">Plain words</p>',
        '<meta name="viewport" content="width=600, height=800"/><style>html{width:600px;height:800px;background:#fdd}'
        'body{padding:50px;background:#fff}body > p.cap{position:absolute;top:700px;left:20px;margin:0;color:#c00}</style>')
    # (Round 22, third review) A fixed page that paints no background of its own.
    epub_items(books / "fixed-plain.epub", "Fixed Plain", [("q1", "q1.xhtml", "application/xhtml+xml", "")], ["q1"],
        {"q1.xhtml": xhtml("Plain", "<p>Unpainted page words</p>", '<meta name="viewport" content="width=600, height=800"/>')}, "urn:fixed-plain")
    with zipfile.ZipFile(books / "fixed-plain.epub") as z0:
        parts = {n: z0.read(n) for n in z0.namelist()}
    parts["OEBPS/content.opf"] = parts["OEBPS/content.opf"].replace(b"</metadata>", b'<meta property="rendition:layout">pre-paginated</meta></metadata>')
    with zipfile.ZipFile(books / "fixed-plain.epub", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), parts.pop("mimetype"))
        for n, d in parts.items(): z.writestr(n, d)
    # (Round 22, fourth review) Pages coloured on html with the body left unset, a body with bgcolor, and a body
    # whose background is none.
    vp = '<meta name="viewport" content="width=600, height=800"/>'
    epub_items(books / "fixed-colours.epub", "Fixed Colours", [(f"k{i}", f"k{i}.xhtml", "application/xhtml+xml", "") for i in (1, 2, 3)], ["k1", "k2", "k3"],
        {"k1.xhtml": xhtml("Navy", "<p>Navy page words</p>", vp + "<style>html{background:#036;color:#fff}</style>"),
         "k2.xhtml": xhtml("Bgcolor", "<p>Black page words</p>", vp).replace("<body>", '<body bgcolor="#000000" text="#ffffff">'),
         "k3.xhtml": xhtml("None", "<p>Unpainted words</p>", vp + "<style>body{background:none}</style>")}, "urn:fixed-colours")
    with zipfile.ZipFile(books / "fixed-colours.epub") as z0:
        parts = {n: z0.read(n) for n in z0.namelist()}
    parts["OEBPS/content.opf"] = parts["OEBPS/content.opf"].replace(b"</metadata>", b'<meta property="rendition:layout">pre-paginated</meta></metadata>')
    with zipfile.ZipFile(books / "fixed-colours.epub", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), parts.pop("mimetype"))
        for n, d in parts.items(): z.writestr(n, d)

    # (Round 22, fifth review) A page coloured black on its html (manga, photo books), body unset.
    epub_items(books / "fixed-black.epub", "Fixed Black", [("b1", "b1.xhtml", "application/xhtml+xml", "")], ["b1"],
        {"b1.xhtml": xhtml("Black", "<p>White on black words</p>", vp + "<style>html{background:#000;color:#fff}</style>")}, "urn:fixed-black")
    with zipfile.ZipFile(books / "fixed-black.epub") as z0:
        parts = {n: z0.read(n) for n in z0.namelist()}
    parts["OEBPS/content.opf"] = parts["OEBPS/content.opf"].replace(b"</metadata>", b'<meta property="rendition:layout">pre-paginated</meta></metadata>')
    with zipfile.ZipFile(books / "fixed-black.epub", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), parts.pop("mimetype"))
        for n, d in parts.items(): z.writestr(n, d)

    # (Round 22, final review) A page coloured by a stylesheet from another site (which arrives late), and one
    # coloured only while the window is wide (a media query).
    epub_items(books / "fixed-late.epub", "Fixed Late", [("l1", "l1.xhtml", "application/xhtml+xml", ""), ("l2", "l2.xhtml", "application/xhtml+xml", "")], ["l1", "l2"],
        {"l1.xhtml": xhtml("Late", "<p>Late sheet words</p>", vp + '<link rel="stylesheet" href="http://localhost:8792/late.css"/>'),
         "l2.xhtml": xhtml("Wide", "<p>Wide only words</p>", vp + "<style>@media (min-width:900px){html{background:#036;color:#fff}}</style>")}, "urn:fixed-late")
    with zipfile.ZipFile(books / "fixed-late.epub") as z0:
        parts = {n: z0.read(n) for n in z0.namelist()}
    parts["OEBPS/content.opf"] = parts["OEBPS/content.opf"].replace(b"</metadata>", b'<meta property="rendition:layout">pre-paginated</meta></metadata>')
    with zipfile.ZipFile(books / "fixed-late.epub", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), parts.pop("mimetype"))
        for n, d in parts.items(): z.writestr(n, d)

    # E-20: fixed-layout books with hand-written packages: right to left, EPUB 2 (a meta, or Apple's display
    # options), and a page using vw units and a fixed position.
    def fxl_book(name, uid, pages, meta="", props=None, version="3.0", ppd="", extra=None, heads=None):
        items = "".join(f'<item id="f{i}" href="f{i}.xhtml" media-type="application/xhtml+xml"/>' for i in range(len(pages)))
        refs = "".join(f'<itemref idref="f{i}"{(" properties=" + chr(34) + props[i] + chr(34)) if props and props[i] else ""}/>' for i in range(len(pages)))
        opf = (f'<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="{version}" unique-identifier="uid">'
               f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">{uid}</dc:identifier><dc:title>{name}</dc:title>'
               f'<dc:language>en</dc:language>{meta}</metadata><manifest>{items}<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest>'
               f'<spine toc="ncx"{(" page-progression-direction=" + chr(34) + ppd + chr(34)) if ppd else ""}>{refs}</spine></package>')
        ncx = ('<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head/><docTitle><text>x</text></docTitle><navMap>'
               '<navPoint id="n1" playOrder="1"><navLabel><text>Start</text></navLabel><content src="f0.xhtml"/></navPoint></navMap></ncx>')
        with zipfile.ZipFile(books / f"{name}.epub", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
            z.writestr("META-INF/container.xml", """<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""")
            z.writestr("OEBPS/content.opf", opf); z.writestr("OEBPS/toc.ncx", ncx)
            for i, body in enumerate(pages):
                z.writestr(f"OEBPS/f{i}.xhtml", xhtml(f"P{i + 1}", body, vp if heads is None or heads[i] is None else heads[i]))
            for n, d in (extra or {}).items(): z.writestr(n, d)
    pg = lambda n: f'<p class="n">Page {n} text</p>'
    fxl_book("fixed-rtl", "urn:fixed-rtl", [pg(1), pg(2), pg(3)], '<meta property="rendition:layout">pre-paginated</meta>', ppd="rtl")
    fxl_book("fixed-sides", "urn:fixed-sides", [pg(1), pg(2), pg(3), pg(4)], '<meta property="rendition:layout">pre-paginated</meta>',
             props=["page-spread-left", "page-spread-right", "page-spread-center", ""])
    fxl_book("fixed-epub2", "urn:fixed-epub2", [pg(1), pg(2)], '<meta name="fixed-layout" content="true"/>', version="2.0")
    fxl_book("fixed-apple", "urn:fixed-apple", [pg(1), pg(2)], "", version="2.0",
             extra={"META-INF/com.apple.ibooks.display-options.xml": '<?xml version="1.0"?><display_options><platform name="*"><option name="fixed-layout">true</option></platform></display_options>'})
    # (Round 23 review) A spread whose facing page has no size (so it can't be shown); an EPUB 3 book marked
    # reflowable that also has EPUB 2's fixed-layout meta and Apple's display options (reflowable all the same).
    fxl_book("fixed-many", "urn:fixed-many", [pg(n) for n in range(1, 7)], '<meta property="rendition:layout">pre-paginated</meta>')
    fxl_book("fixed-nosize", "urn:fixed-nosize", [pg(1), pg(2), pg(3)], '<meta property="rendition:layout">pre-paginated</meta>', heads=[None, None, ""])
    fxl_book("fixed-epub3-reflow", "urn:fixed-epub3-reflow", [pg(1), pg(2)], '<meta property="rendition:layout">reflowable</meta><meta name="fixed-layout" content="true"/>',
             extra={"META-INF/com.apple.ibooks.display-options.xml": '<?xml version="1.0"?><display_options><platform name="*"><option name="fixed-layout">true</option></platform></display_options>'})
    # (M-86) A reflowable right-to-left book, no fixed pages: turns right to left all the same.
    fxl_book("rtl-reflow", "urn:rtl-reflow", [pg(1), pg(2), pg(3)], ppd="rtl", heads=["", "", ""])
    fxl_book("fixed-units", "urn:fixed-units", ['<div id="half" style="width:50vw;height:10vh;background:#c00"></div><div id="pin" style="position:fixed;right:0;bottom:0;width:40px;height:40px;background:#00c"></div><p>Units page</p>'],
             '<meta property="rendition:layout">pre-paginated</meta>')

    # (Round 22, second review) A vertically written page (Japanese fixed-layout books), and one that clears html's background.
    fx3 = xhtml("Vertical", '<p class="v">縦書きのページ</p>', '<meta name="viewport" content="width=600, height=1600"/><style>html{writing-mode:vertical-rl}body{background:#fff}</style>')
    fx4 = xhtml("Clear", '<p>Clear html</p>', '<meta name="viewport" content="width=600, height=800"/><style>html{background:transparent}body{background:#ff0}</style>')
    epub_items(books / "fixed-styled.epub", "Fixed Styled", [("s1", "s1.xhtml", "application/xhtml+xml", ""), ("s2", "s2.xhtml", "application/xhtml+xml", ""),
        ("s3", "s3.xhtml", "application/xhtml+xml", "")], ["s1", "s2", "s3"], {"s1.xhtml": fx2, "s2.xhtml": fx3, "s3.xhtml": fx4}, "urn:fixed-styled")
    with zipfile.ZipFile(books / "fixed-styled.epub") as z0:
        parts = {n: z0.read(n) for n in z0.namelist()}
    parts["OEBPS/content.opf"] = parts["OEBPS/content.opf"].replace(b"</metadata>", b'<meta property="rendition:layout">pre-paginated</meta></metadata>')
    with zipfile.ZipFile(books / "fixed-styled.epub", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), parts.pop("mimetype"))
        for n, d in parts.items(): z.writestr(n, d)

    # Right-to-left manga (E-9): five pages, ComicInfo's Manga "YesAndRightToLeft".
    with zipfile.ZipFile(books / "manga.cbz", "w") as z:
        for i in range(1, 6):
            z.writestr(f"p{i:02}.png", png(60, 90, ((i * 50) % 255, 80, 160)))
        z.writestr("ComicInfo.xml", "<ComicInfo><Title>Test Manga</Title><Manga>YesAndRightToLeft</Manga></ComicInfo>")

    # A comic of tall pages (taller than the screen once scaled to its width in the scroll layout).
    with zipfile.ZipFile(books / "tall.cbz", "w") as z:
        for i in range(1, 7):
            z.writestr(f"page{i}.png", png(100, 750, ((i * 40) % 255, 120, 200)))

    # A second bookshelf, named by folder-cfg's BOOKSHELF (T-16), and a second voice folder (TTS_SERVER).
    (SITE / "shelf2").mkdir()
    (SITE / "shelf2" / "second-shelf.md").write_text("# Second Shelf\n\nOnly on the second shelf.\n")
    os.symlink("tts-voices", SITE / "alt-voices")

    # A server voice for the mock Breeze API.
    wav(SITE / "tts-voices" / "narrator.wav", 2.0)
    # Two folders whose config names a voice by the same relative address, a different recording in each, the same
    # size and date (so the same version), for ZONOS3 (round 34 review, M-206).
    clip = (SITE / "tts-voices" / "narrator.wav").read_bytes()
    for folder, b in (("zonos-rel-a", clip), ("zonos-rel-b", clip[:-2] + bytes([(clip[-2] + 7) % 256, clip[-1]]))):
        (SITE / folder).mkdir()
        os.symlink(REPO / "index.html", SITE / folder / "index.html")
        (SITE / folder / "voice.wav").write_bytes(b)
        os.utime(SITE / folder / "voice.wav", (1700000000, 1700000000))
        (SITE / folder / "reader-config.json").write_text(json.dumps({"LIB_FILES": "/reader/", "ZONOS_VOICES": "Here = voice.wav"}))
    wav(SITE / "tts-voices" / "second.wav", 1.5)
    wav(SITE / "tts-voices" / "teller.wav", 4.0)   # (a Reverb site voice, its words in teller.txt: E-50)
    wav(SITE / "tts-voices" / "reverb-clip.wav", 4.0)   # (long enough for Reverb's voice maker, 3 s at least)
    (SITE / "tts-voices" / "voices.json").write_text(json.dumps({"voices": [
        {"id": "narrator", "name": "Test narrator", "ref_audio": "narrator.wav", "ref_text": "A test clip.", "seed": 42, "cfg_scale": 1.0},
        {"id": "second", "name": "Second narrator", "ref_audio": "second.wav", "ref_text": "Another clip.", "seed": 42},
        # Clips outside the voices folder (REVIEW.md L-12): left out of the list.
        {"id": "elsewhere", "name": "Other site", "ref_audio": f"{REMOTE}/clip.wav", "ref_text": "x"},
        # ... but one with an instruction falls back to it (L-28).
        {"id": "described", "name": "Described", "ref_audio": f"{REMOTE}/clip2.wav", "ref_text": "x", "instruction": "A calm voice."},
        {"id": "up", "name": "Up a folder", "ref_audio": "../reader/books/clip.wav", "ref_text": "x"},
        {"id": "encoded", "name": "Encoded dots", "ref_audio": "%2e%2e/reader/clip.wav", "ref_text": "x"},
        {"id": "rooted", "name": "From the root", "ref_audio": "/clip.wav", "ref_text": "x"},
        # (E-52) A Pocket browser voice from a Pocket voice server's studio: in Pocket's list, not the server voice's.
        {"id": "site-anna", "name": "Site Anna", "pocket": {"english_2026-04": "pocket/english_2026-04/voices.bin"}}]}))
    # Its merged file: a real voice state (a built-in voice of the self-hosted bundle, when fetched) renamed site:site-anna.
    own = REPO / "pocket" / "model" / "english_2026-04" / "voices.bin"
    if own.exists():
        data = own.read_bytes()
        at, rec = 9, None
        for _ in range(struct.unpack_from("<I", data, 5)[0]):
            start = at
            nl = struct.unpack_from("<H", data, at)[0]; at += 2 + nl
            tc = struct.unpack_from("<H", data, at)[0]; at += 2
            for _ in range(tc):
                kl = struct.unpack_from("<H", data, at)[0]; at += 2 + kl
                rank = data[at + 1]; at += 2 + 4 * rank
                at += 4 + struct.unpack_from("<I", data, at)[0]
            rec = (start, nl, at)
            if data[start + 2:start + 2 + nl] == b"jean":
                break
        start, nl, end = rec
        name = b"site:site-anna"
        (SITE / "tts-voices" / "pocket" / "english_2026-04").mkdir(parents=True, exist_ok=True)
        (SITE / "tts-voices" / "pocket" / "english_2026-04" / "voices.bin").write_bytes(
            b"PTVB1" + struct.pack("<I", 1) + struct.pack("<H", len(name)) + name + data[start + 2 + nl:end])
    # Round 40 review: hostile files that froze or crashed the tab.
    # (H-59) A list item followed by 100,000 lines without a blank one: quadratic in marked.
    (books / "long-list.md").write_text("# Long list\n\n- a\n" + "b\n" * 100000 + "\nAfter the long list.\n")
    # (L-461) Nesting deeper than marked can follow.
    (books / "deep-nest.md").write_text(">" * 10000 + " x\n")
    # (H-60) <use> fan-outs: ten copies of the level below at each of seven levels (ten million copies, about 1 KB).
    def fanout(levels=7):
        g = '<g id="l0"><rect width="1" height="1"/></g>' + "".join(f'<g id="l{i}">' + f'<use href="#l{i - 1}"/>' * 10 + "</g>" for i in range(1, levels + 1))
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><defs>{g}</defs><use href="#l{levels}"/></svg>'
    (books / "use-fanout.html").write_text(f"<!doctype html><html><head><title>Fan-out</title></head><body><h1>Fan-out page</h1><p>Before.</p>{fanout()}<p>After the picture.</p></body></html>")
    from urllib.parse import quote
    (books / "use-data.html").write_text(f'<!doctype html><html><head><title>Fan-out data</title><style>p.bg{{background:url("data:image/svg+xml,{quote(fanout())}")}}</style></head>'
                                         f'<body><h1>Data fan-out</h1><p class="bg">Styled.</p><img alt="fan" src="data:image/svg+xml,{quote(fanout())}"><p>After the data picture.</p>'
                                         f'<img alt="ok" src="data:image/svg+xml,{quote('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>')}"></body></html>')
    cover_items = [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("cov", "cover.svg", "image/svg+xml", 'properties="cover-image"')]
    epub_items(books / "svg-cover-fanout.epub", "SVG Cover Fan-out", cover_items, ["c1"],
               {"c1.xhtml": xhtml("One", "<h1>One</h1><p>The book with a fan-out cover.</p>"), "cover.svg": fanout()}, "urn:svg-cover-fanout")
    # (M-216) A PNG of 20,000 by 20,000 pixels (1 bit, about 50 KB): as the cover and in a page.
    def huge_png(w=20000, h=20000):
        row = b"\0" + b"\0" * ((w + 7) // 8)
        chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 1, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * h, 9)) + chunk(b"IEND", b"")
    big = huge_png()
    epub_items(books / "huge-picture.epub", "Huge Picture", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("cov", "huge.png", "image/png", 'properties="cover-image"'),
               ("ok", "ok.png", "image/png", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><p>Before the huge picture.</p><img alt="huge" src="huge.png"/><img alt="fine" src="ok.png"/><p>After the huge picture.</p>'),
                "huge.png": big, "ok.png": png(40, 30, (200, 50, 50))}, "urn:huge-picture")
    # Round 41: the round 40 fixes' bypasses and regressions.
    (books / "quote-list.md").write_text("# Quoted list\n\n> - a\n" + "> b\n" * 100000)
    (books / "fence-trick.md").write_text("# Fence trick\n\n```x``` code\n\n- a\n" + "b\n" * 100000)
    # A sprite of about 11,000 copies, used 2,000 times by a page (22 million).
    sprite = '<svg xmlns="http://www.w3.org/2000/svg"><defs><g id="l0"><rect width="1" height="1"/></g>' + "".join(f'<g id="l{i}">' + f'<use href="#l{i - 1}"/>' * 10 + "</g>" for i in range(1, 5)) + "</defs></svg>"
    epub_items(books / "sprite-fanout.epub", "Sprite Fan-out", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("sp", "sprite.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>Sprites</h1>' + '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><use href="sprite.svg#l4"/></svg>' * 2000 + "<p>After the sprites.</p>"),
                "sprite.svg": sprite}, "urn:sprite-fanout")
    # A sprite of small icons used many times: kept.
    icons = '<svg xmlns="http://www.w3.org/2000/svg"><defs><symbol id="dot" viewBox="0 0 2 2"><circle cx="1" cy="1" r="1"/></symbol></defs></svg>'
    epub_items(books / "sprite-icons.epub", "Sprite Icons", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("sp", "icons.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>Icons</h1>' + '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><use href="icons.svg#dot"/></svg>' * 50 + "<p>After the icons.</p>"),
                "icons.svg": icons}, "urn:sprite-icons")
    space_fan = quote(fanout())
    (books / "data-space.html").write_text(f'<!doctype html><html><head><title>Data space</title><style>p.bg{{background:url("data: image/svg+xml,{space_fan}")}}</style></head>'
                                           f'<body><h1>Data space</h1><p class="bg">Styled.</p><img alt="fan" src="data: image/svg+xml,{space_fan}"><p>After the spaced picture.</p></body></html>')
    pct = "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'><rect width='100%' height='100%'/></svg>"
    (books / "data-percent.html").write_text(f'<!doctype html><html><head><title>Data percent</title></head><body><h1>Percent</h1><img alt="pct" src="data:image/svg+xml,{pct}"><p>After.</p></body></html>')
    # Many cheap <use> of glyphs, as MathJax's SVG output: kept.
    glyphs = '<svg xmlns="http://www.w3.org/2000/svg" width="0" height="0"><defs>' + "".join(f'<path id="g{i}" d="M0 0h{i}v1z"/>' for i in range(6)) + "</defs></svg>"
    formula = '<svg xmlns="http://www.w3.org/2000/svg" width="30" height="6">' + "".join(f'<use href="#g{i}" x="{i * 5}"/>' for i in range(6)) + "</svg>"
    (books / "many-glyphs.html").write_text(f"<!doctype html><html><head><title>Many glyphs</title></head><body><h1>Glyphs</h1>{glyphs}" + f"<p>{formula}</p>" * 9000 + "<p>After the glyphs.</p></body></html>")
    # Huge pictures past the type check: a data: PNG in a page and in an SVG, one typed image/x-png, one not listed,
    # and a GIF whose frame is larger than its "screen".
    b64 = base64.b64encode(big).decode()
    (books / "data-huge.html").write_text(f'<!doctype html><html><head><title>Data huge</title></head><body><h1>Data huge</h1><img alt="huge" src="data:image/png;base64,{b64}"><p>After the data picture.</p></body></html>')
    gif = b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0) + b"\x2c" + struct.pack("<HHHHB", 0, 0, 20000, 20000, 0) + b"\x02\x02\x4c\x01\x00\x3b"
    epub_items(books / "huge-other.epub", "Huge Other", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("x", "x.png", "image/x-png", ""), ("s", "p.svg", "image/svg+xml", ""),
               ("g", "f.gif", "image/gif", ""), ("ok", "ok.png", "image/png", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><img alt="xpng" src="x.png"/><img alt="dat" src="h.dat"/><img alt="svg" src="p.svg"/><img alt="gif" src="f.gif"/><img alt="fine" src="ok.png"/><p>After the huge pictures.</p>'),
                "x.png": big, "h.dat": big, "g.gif": gif, "f.gif": gif, "ok.png": png(40, 30, (50, 200, 50)),
                "p.svg": f'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><image href="data:image/png;base64,{b64}" width="10" height="10"/><rect width="5" height="5"/></svg>'}, "urn:huge-other")
    # Round 42: more ways round the defences, and a large ordinary document that must stay Markdown.
    (books / "item-html.md").write_text("# Item HTML\n\n- a\n<b>x</b>\n" + "b\n" * 60000)
    (books / "long-emphasis.md").write_text("# Emphasis\n\n" + "*a" * 200000 + "\n")
    (books / "big-normal.md").write_text("# Big normal\n\n" + "".join(f"## Part {i}\n\nParagraph {i} with *emphasis* and a [link](#p{i}).\n\n- item {i}\n- another\n\n" for i in range(3000)))
    pct = fanout(6).replace('href="#l', 'href="#%6c')
    (books / "use-pct.html").write_text(f"<!doctype html><html><head><title>Use pct</title></head><body><h1>Encoded</h1>{pct}<p>After the encoded picture.</p></body></html>")
    whole = '<svg xmlns="http://www.w3.org/2000/svg">' + '<g id="l0"><rect width="1" height="1"/></g>' + "".join(f'<g id="l{i}">' + f'<use href="#l{i - 1}"/>' * 10 + "</g>" for i in range(1, 4)) + "</svg>"
    epub_items(books / "use-whole.epub", "Use Whole", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("sp", "whole.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>Whole</h1>' + '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><use href="whole.svg"/></svg>' * 2000 + "<p>After the whole files.</p>"),
                "whole.svg": whole}, "urn:use-whole")
    deep = "<div>" * 20000 + '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><defs><rect id="r" width="4" height="4"/></defs><use href="#r"/></svg>' + "</div>" * 20000
    (books / "deep-use.html").write_text(f"<!doctype html><html><head><title>Deep use</title></head><body><h1>Deep</h1>{deep}<p>After the deep picture.</p></body></html>")
    odd = "".join(f'<img alt="{n}" src="data:{t},{b64}">' for n, t in (("oct", "application/octet-stream;base64"), ("none", ";base64"), ("text", "text/plain;base64")))
    (books / "data-odd.html").write_text(f'<!doctype html><html><head><title>Data odd</title></head><body><h1>Odd</h1>{odd}<p>After the odd pictures.</p></body></html>')
    epub_items(books / "huge-typed.epub", "Huge Typed", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("a", "a.png", "audio/mpeg", ""), ("b", "b.png", "image/svgz", ""),
               ("c", "c.mp3", "audio/mpeg", ""), ("ok", "ok.png", "image/png", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><img alt="a" src="a.png"/><img alt="b" src="b.png"/><img alt="c" src="c.mp3"/><img alt="fine" src="ok.png"/><p>After the typed pictures.</p>'),
                "a.png": big, "b.png": big, "c.mp3": big, "ok.png": png(40, 30, (50, 50, 200))}, "urn:huge-typed")
    # Round 43.
    # A worker error must count as a failure: nesting deeper than the worker's stack, then a slow list.
    (books / "deep-then-list.md").write_text("# Deep then list\n\n" + "> " * 1200 + "x\n\n- a\n" + "b\n" * 80000)
    # Working icon uses with a few broken references: the working ones stay.
    icons = '<svg xmlns="http://www.w3.org/2000/svg" width="0" height="0"><defs><symbol id="star" viewBox="0 0 2 2"><circle cx="1" cy="1" r="1"/></symbol></defs></svg>'
    page = icons + '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><use href="#star"/></svg>' * 400 + '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><use href="#icon-missing"/></svg>' * 40
    (books / "use-broken.html").write_text(f"<!doctype html><html><head><title>Use broken</title></head><body><h1>Icons</h1>{page}<p>After the icons.</p></body></html>")
    # JPEGs of 20,000 x 20,000 whose size marker the old check missed: stray bytes before it, or past 512 KB.
    def jpeg(junk=b"", pad=0):
        soi = b"\xff\xd8"
        app = b"".join(b"\xff\xef" + struct.pack(">H", 65535) + b"\0" * 65533 for _ in range(pad))
        sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, 20000, 20000, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
        return soi + app + junk + sof + b"\xff\xd9"
    epub_items(books / "jpeg-tricks.epub", "JPEG Tricks", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("j1", "junk.jpg", "image/jpeg", ""), ("j2", "far.jpg", "image/jpeg", ""), ("ok", "ok.png", "image/png", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><img alt="junk" src="junk.jpg"/><img alt="far" src="far.jpg"/><img alt="fine" src="ok.png"/><p>After the JPEGs.</p>'),
                "junk.jpg": jpeg(b"\x00\x01\x02\x03"), "far.jpg": jpeg(pad=9), "ok.png": png(40, 30, (90, 90, 90))}, "urn:jpeg-tricks")
    # Long words in HTML, and in plain text with characters outside the BMP on the 200-character boundaries.
    (books / "long-word.html").write_text("<!doctype html><html><head><title>Long word</title></head><body><h1>Word</h1><p>" + "*a" * 200000 + "</p><p>After the word.</p></body></html>")
    (books / "long-cjk.txt").write_text("Long CJK\n\n" + ("一" * 199 + "𠮷") * 8 + "\n")
    # An SVG <use> by about:srcdoc, the page itself, with remote content on.
    (SITE / "folder-remote" / "srcdoc-use.html").write_text("<!doctype html><html><head><title>Srcdoc use</title></head><body><h1>Srcdoc</h1>" + fanout(6).replace('href="#', 'href="about:srcdoc#') + "<p>After the srcdoc picture.</p></body></html>")
    # Round 44.
    # (H-71) A slow list inside a footnote: the worker reads footnotes as the page does.
    (books / "fn-slow.md").write_text("# Footnote slow\n\nSee the note.[^1]\n\n[^1]: - a\n" + "x\n" * 60000)
    # A long document with footnotes, math and emoji, read from the worker's tokens: drawn as before.
    body = "".join(f"## Part {i}\n\nParagraph {i} with a note[^n{i}], math $a_{i}+b$ and :smile: here.\n\n[^n{i}]: The note of part {i}.\n\n" for i in range(400))
    (books / "long-extras.md").write_text("# Long extras\n\n" + body)
    # (H-70) Markers nested in markers, and masks in masks, inline and as a picture; and a plain marker, kept.
    def markers(n=30, k=4):
        pts = " ".join(f"{i % 7},{(i * 3) % 5}" for i in range(n))
        defs = f'<marker id="m0" markerWidth="1" markerHeight="1"><circle r="0.5"/></marker>' + "".join(
            f'<marker id="m{j}" markerWidth="8" markerHeight="8"><polyline points="{pts}" marker-mid="url(#m{j - 1})" fill="none" stroke="black"/></marker>' for j in range(1, k))
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"><defs>{defs}</defs><polyline points="{pts}" marker-mid="url(#m{k - 1})" fill="none" stroke="black"/></svg>'
    def masks(k=7):
        defs = '<mask id="k0"><rect width="10" height="10" fill="white"/></mask>' + "".join(f'<mask id="k{j}">' + f'<rect width="10" height="10" fill="white" mask="url(#k{j - 1})"/>' * 10 + "</mask>" for j in range(1, k))
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><defs>{defs}</defs><rect width="20" height="20" mask="url(#k{k - 1})"/></svg>'
    plain = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><defs><marker id="arrow" markerWidth="4" markerHeight="4"><path d="M0,0 L4,2 L0,4 z"/></marker></defs><line x1="0" y1="10" x2="30" y2="10" stroke="black" marker-end="url(#arrow)"/></svg>'
    (books / "nested-effects.html").write_text(f"<!doctype html><html><head><title>Nested effects</title></head><body><h1>Effects</h1>{markers()}{masks()}{plain}<p>After the effects.</p></body></html>")
    epub_items(books / "nested-effects.epub", "Nested Effects Pictures", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("m", "markers.svg", "image/svg+xml", ""), ("k", "masks.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><img alt="markers" src="markers.svg"/><img alt="masks" src="masks.svg"/><p>After the effect pictures.</p>'),
                "markers.svg": markers(), "masks.svg": masks()}, "urn:nested-effects")
    # Round 45.
    # A long document with notes defined inside a list item and inside a quote, and a note's own note.
    pad = "".join(f"Paragraph {i} of padding text that makes the document long.\n\n" for i in range(500))
    (books / "fn-list-long.md").write_text("# Notes in lists\n\nSee the list note[^a], the quote note[^b] and the outer note[^c].\n\n" + pad
        + "- an item\n\n  [^a]: The list note.\n\n> a quote\n>\n> [^b]: The quote note.\n\n[^c]: The outer note, with its own[^d].\n\n[^d]: The inner note.\n")
    # 30,000 notes.
    (books / "notes-30k.md").write_text("# Many notes\n\n" + "".join(f"Note {i}[^n{i}].\n\n" for i in range(30000)) + "".join(f"[^n{i}]: Body {i}.\n\n" for i in range(30000)))
    # A table cell past the piece limit, and a paragraph after it that keeps its formatting.
    (books / "table-cell.md").write_text("# Table cell\n\n| a | b |\n|---|---|\n| " + "*x* " * 25000 + "| fine |\n\nAfter the table, **bold** stays.\n")
    # A paragraph past the piece limit among ordinary ones: only it is shown as plain text.
    (books / "one-slow-block.md").write_text("# One slow block\n\nBefore, **bold** stays.\n\n" + "*x* " * 25000 + "\n\nAfter, *emphasis* stays.\n")
    # (H-70) Arrowheads, kept: Inkscape's style attributes, and a marker set in a style sheet; masks and clips one level
    # deep, kept; and the ways round the depth count, each capped.
    SV = 'xmlns="http://www.w3.org/2000/svg"'
    inkscape = f'<svg {SV} width="60" height="20"><defs><marker id="Arrow1Lend" style="overflow:visible" orient="auto"><path style="fill-rule:evenodd;stroke:#000" d="M0,0 L-4,2 L-4,-2 z"/></marker></defs><path style="fill:none;stroke:#000;marker-end:url(#Arrow1Lend)" d="M2,10 H50"/></svg>'
    sheet_arrow = f'<svg {SV} width="60" height="20"><style>.arrow{{marker-end:url(#ah);stroke:#000}}</style><defs><marker id="ah" orient="auto"><path d="M0,0 L4,2 L0,4 z"/></marker></defs><line class="arrow" x1="2" y1="10" x2="50" y2="10"/></svg>'
    (books / "arrows.html").write_text(f"<!doctype html><html><head><title>Arrows</title><style>.css-arrow{{marker-end:url(#cah)}}</style></head><body><h1>Arrows</h1>{inkscape}{sheet_arrow}<svg {SV} width=\"60\" height=\"20\"><defs><marker id=\"cah\"><path d=\"M0,0 L4,2 L0,4 z\"/></marker></defs><line class=\"css-arrow\" stroke=\"black\" x1=\"2\" y1=\"10\" x2=\"50\" y2=\"10\"/></svg><p>After the arrows.</p></body></html>")
    epub_items(books / "arrows.epub", "Arrow Pictures", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("a", "ink.svg", "image/svg+xml", ""), ("b", "sheet.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><img alt="ink" src="ink.svg"/><img alt="sheet" src="sheet.svg"/><p>After the arrow pictures.</p>'), "ink.svg": inkscape, "sheet.svg": sheet_arrow}, "urn:arrows")
    kept = (f'<svg {SV} width="20" height="20"><defs><path id="sp" d="M0 0h10v10z"/><mask id="sketch" fill="white"><use href="#sp"/></mask></defs><g mask="url(#sketch)"><use href="#sp" fill="red"/></g></svg>'
        f'<svg {SV} width="20" height="20"><defs><clipPath id="c0"><rect width="5" height="5"/></clipPath><path id="cp" d="M0 0h10v10z" clip-path="url(#c0)"/><clipPath id="c1"><use href="#cp"/></clipPath></defs><rect width="9" height="9" clip-path="url(#c1)"/></svg>'
        f'<svg {SV} width="20" height="20"><defs><filter id="blur"><feGaussianBlur stdDeviation="2"/></filter><mask id="ai"><rect width="9" height="9" fill="white" filter="url(#blur)"/></mask></defs><rect width="9" height="9" mask="url(#ai)"/></svg>')
    (books / "effects-kept.html").write_text(f"<!doctype html><html><head><title>Effects kept</title></head><body><h1>Kept</h1>{kept}<p>After the kept effects.</p></body></html>")
    def chain(n, ref, top=None, extra=""):
        # Masks k0..k{n-1}, each holding ten rects that point to the one before; the top rect to the last.
        defs = '<mask id="k0"><rect width="10" height="10" fill="white"/></mask>' + "".join(f'<mask id="k{j}">' + f'<rect width="10" height="10" fill="white" {ref(j - 1)}/>' * 10 + "</mask>" for j in range(1, n))
        return f'<svg {SV} width="20" height="20">{extra}<defs>{defs}</defs><rect width="20" height="20" {(top or ref)(n - 1)}/></svg>'
    tricks = {
        "webkit": chain(7, lambda j: f'style="-webkit-mask:url(#k{j})"'),
        "image": chain(7, lambda j: f'style="mask-image:url(#k{j})"'),
        "escaped": chain(7, lambda j: f'mask="url(#\\6b {j})"'),
        "vars": chain(7, lambda j: f'style="--m:url(#k{j});mask:var(--m)"'),
        "sheet": chain(7, lambda j: f'class="c{j}"', extra="<style>" + "".join(f".c{j}{{mask:url(#k{j})}}" for j in range(7)) + "</style>"),
    }
    smil = '<mask id="k0"><rect width="10" height="10" fill="white"/></mask>' + "".join(f'<mask id="s{j}"><rect width="10" height="10"><set attributeName="mask" to="url(#k0)"/></rect></mask>' for j in range(3))
    tricks["smil"] = f'<svg {SV} width="20" height="20"><defs>{smil}</defs><rect width="20" height="20" mask="url(#s2)"/></svg>'
    (books / "effect-tricks.html").write_text("<!doctype html><html><head><title>Effect tricks</title></head><body><h1>Tricks</h1>" + "".join(f'<div class="t-{k}">{v}</div>' for k, v in tricks.items()) + "<p>After the tricks.</p></body></html>")
    # Round 46.
    # (H-78 to H-83) Ways round round 45's check, each a chain of masks seven deep, or a cost no depth bounds.
    by = {
        "varfb": chain(7, lambda j: f'style="mask:var(--n, url(#k{j}))"'),
        "scope": chain(7, lambda j: f'class="a{j}"', extra="<style>" + "".join(f"@scope (.a{j}) {{ :scope {{ mask: url(#k{j}) }} }}" for j in range(7)) + "</style>"),
        "import": '<style>@import url("bypass-imp.css");</style>' + chain(7, lambda j: f'class="c{j}"'),
        "mark": '<p><a href="#top">top</a></p>' + chain(7, lambda j: f'class="c{j}"', extra="<style>" + "".join(f"html:has([data-spine-path]) .c{j}{{mask:url(#k{j})}}" for j in range(7)) + "</style>"),
    }
    names = ["open", "close", "write", "writeln", "hasFocus", "getElementById", "createElement"]
    adefs = f'<mask id="{names[0]}"><rect width="10" height="10" fill="white"/></mask>' + "".join(f'<mask id="{names[j]}">' + f'<rect width="10" height="10" fill="white" mask="url(#{names[j - 1]})"/>' * 10 + "</mask>" for j in range(1, 7))
    by["alias"] = "".join(f'<img name="pic" id="{nm}" alt="" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">' for nm in names) + f'<svg {SV} width="20" height="20"><defs>{adefs}</defs><rect width="20" height="20" mask="url(#{names[6]})"/></svg>'
    (books / "bypass-imp.css").write_text("".join(f".c{j}{{mask:url(#k{j})}}" for j in range(7)))
    pts = " ".join(f"{i % 97},{(i * 7) % 89}" for i in range(20000))
    by["marker-fan"] = f'<svg {SV} width="100" height="100"><defs><marker id="busy" markerWidth="4" markerHeight="4">' + '<circle r="1"/>' * 500 + f'</marker></defs><polyline fill="none" stroke="black" points="{pts}" marker-mid="url(#busy)"/></svg>'
    fan = '<mask id="f0"><rect width="10" height="10" fill="white"/></mask><mask id="f1">' + '<rect width="10" height="10" fill="white" mask="url(#f0)"/>' * 3000 + '</mask><mask id="f2">' + '<rect width="10" height="10" fill="white" mask="url(#f1)"/>' * 3000 + '</mask>'
    by["mask-fan"] = f'<svg {SV} width="20" height="20"><defs>{fan}</defs>' + '<rect width="20" height="20" mask="url(#f2)"/>' * 30 + '</svg>'
    for k, v in by.items():
        (books / f"bypass-{k}.html").write_text(f"<!doctype html><html><head><title>Bypass {k}</title></head><body><h1 id='top'>Bypass {k}</h1>{v}<p>After the bypass.</p></body></html>")
    svgimp = chain(7, lambda j: f'class="c{j}"', extra='<style>@import url("imp.css");</style>')
    svgvar = chain(7, lambda j: f'style="mask:var(--n, url(#k{j}))"')
    epub_items(books / "bypass-pictures.epub", "Bypass Pictures", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("a", "imp.svg", "image/svg+xml", ""), ("v", "var.svg", "image/svg+xml", ""), ("css", "imp.css", "text/css", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><img alt="imp" src="imp.svg"/><img alt="var" src="var.svg"/><p>After the bypass pictures.</p>'),
                "imp.svg": svgimp, "var.svg": svgvar, "imp.css": "".join(f".c{j}{{mask:url(#k{j})}}" for j in range(7))}, "urn:bypass-pictures")
    # (H-84) References that reach their own target, which the browser ignores, and everyday sheets: all kept.
    legit = (f'<svg {SV} width="60" height="40"><style>@keyframes pulse{{to{{fill:url(#lg)}}}} .pulse{{animation:pulse 1s}} .both{{marker-start:url(#ma);marker-end:url(#mb)}} .x{{& .y{{fill:url(#lg)}}}}</style>'
             '<defs><linearGradient id="lg"><stop offset="0" stop-color="red"/></linearGradient><marker id="ma"><path d="M0,0 L4,2 L0,4 z"/></marker><marker id="mb"><path d="M0,0 L4,2 L0,4 z"/></marker><clipPath id="cl"><rect width="9" height="9"/></clipPath></defs>'
             '<line class="both" stroke="black" x1="2" y1="10" x2="50" y2="10"/><rect class="pulse" width="9" height="9" clip-path="url(#cl)"/><g class="x"><rect class="y" x="20" width="9" height="9"/></g></svg>'
             f'<svg {SV} width="60" height="20"><g marker-end="url(#ga)"><defs><marker id="ga"><path d="M0,0 L4,2 L0,4 z"/></marker></defs><line stroke="black" x1="2" y1="10" x2="50" y2="10"/></g></svg>')
    (books / "effects-everyday.html").write_text(f"<!doctype html><html><head><title>Everyday effects</title><style>svg{{--g:url(#lg)}}</style></head><body><h1>Everyday</h1>{legit}<p>After the everyday effects.</p></body></html>")
    # (H-85) 40,000 line breaks in one Markdown paragraph.
    (books / "many-breaks.md").write_text("# Breaks\n\n" + "a<br>" * 40000 + "\n\nAfter the breaks, **bold** stays.\n")
    # Round 47.
    # (H-86 to H-90) <use> copies of a heavy marker; vertices of "z"; a mask nested in another's element; a heavy picture
    # shown 40 times; 2,000 large blurred rects. And (M-242) 21,000 clip paths, each used once: all kept.
    poly = " ".join(f"{i % 97},{(i * 7) % 89}" for i in range(1000))
    heavy_marker = '<marker id="hm" markerWidth="4" markerHeight="4">' + '<circle r="1"/>' * 400 + '</marker>'
    r47 = {
        "use": f'<svg {SV} width="100" height="100"><defs>{heavy_marker}<g id="hg"><polyline fill="none" stroke="black" points="{poly}" marker-mid="url(#hm)"/></g></defs>' + '<use href="#hg"/>' * 100 + '</svg>',
        "zz": f'<svg {SV} width="100" height="100"><defs><marker id="zm" markerWidth="4" markerHeight="4">' + '<circle r="1"/>' * 500 + '</marker></defs><path stroke="black" d="M1 1' + 'z' * 20000 + '" marker-mid="url(#zm)"/></svg>',
        "nested": f'<svg {SV} width="100" height="100"><defs><mask id="B">' + '<rect width="10" height="10" fill="white"/>' * 1000 + '<mask id="A">' + '<rect width="10" height="10" fill="white" mask="url(#B)"/>' * 200 + '</mask></mask></defs>' + '<rect width="90" height="90" mask="url(#A)"/>' * 300 + '</svg>',
        "blur": f'<svg {SV} width="900" height="600"><defs><filter id="bl"><feGaussianBlur stdDeviation="40"/></filter></defs>' + '<rect width="900" height="600" fill="teal" filter="url(#bl)"/>' * 2000 + '</svg>',
    }
    for k, v in r47.items():
        (books / f"draws-{k}.html").write_text(f"<!doctype html><html><head><title>Draws {k}</title></head><body><h1>Draws {k}</h1>{v}<p>After the drawing.</p></body></html>")
    clips = f'<svg {SV} width="200" height="200"><defs>' + "".join(f'<clipPath id="cp{i}"><rect width="{i % 50 + 1}" height="9"/></clipPath>' for i in range(21000)) + '</defs>' + "".join(f'<rect width="9" height="9" clip-path="url(#cp{i})"/>' for i in range(21000)) + '</svg>'
    (books / "many-clips.html").write_text(f"<!doctype html><html><head><title>Many clips</title></head><body><h1>Clips</h1>{clips}<p>After the clips.</p></body></html>")
    heavy_svg = f'<svg {SV} width="100" height="100"><defs>{heavy_marker}</defs><polyline fill="none" stroke="black" points="{poly}" marker-mid="url(#hm)"/></svg>'
    epub_items(books / "heavy-pictures.epub", "Heavy Pictures", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("h", "heavy.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1>' + "".join(f'<img alt="h{i}" width="{20 + i}" src="heavy.svg"/>' for i in range(40)) + '<p>After the heavy pictures.</p>'), "heavy.svg": heavy_svg}, "urn:heavy-pictures")
    # (M-245) 20,000 small rules before the text.
    (books / "many-rules.html").write_text("<!doctype html><html><head><title>Many rules</title></head><body><style>" + "".join(f".c{i}{{color:red}}" for i in range(20000)) + "</style><p>After the rules.</p></body></html>")
    # (H-91, H-92, M-244) Breaks as </br>, in an HTML block, and as backslashes in a short document.
    (books / "end-breaks.md").write_text("# End breaks\n\n" + "a</br>" * 40000 + "\n\nAfter the end breaks.\n")
    (books / "block-breaks.md").write_text("# Block breaks\n\n<div>\n" + "a<br>" * 40000 + "\n</div>\n\nAfter the block breaks.\n")
    (books / "short-breaks.md").write_text("a" + "\\\n" * 9900 + "\nAfter the short breaks.\n")
    # Round 48.
    # (H-93 to H-98) Effects the estimate missed: a heavy picture as a sheet background on 40 sizes; another file's filter;
    # a blur through a custom property and @scope on 1,500 divs; one filter named 100 times; feMorphology; CSS blur and
    # backdrop-filter with no SVG.
    stacked = "position:absolute;left:0;top:0;width:900px;height:600px"
    fx48 = {
        "var": '<svg width="0" height="0"><filter id="b48"><feGaussianBlur stdDeviation="30"/></filter></svg><style>:root{--f:url(#b48)} .d{filter:var(--f);' + stacked + '}</style>' + '<div class="d">x</div>' * 1500,
        "scope": '<svg width="0" height="0"><filter id="b48"><feGaussianBlur stdDeviation="30"/></filter></svg><style>@scope (body){ .d{filter:url(#b48)} } .d{' + stacked + '}</style>' + '<div class="d">x</div>' * 1500,
        "repeat": f'<svg {SV} width="900" height="600"><defs><filter id="b48"><feGaussianBlur stdDeviation="20"/></filter></defs><style>@scope (svg){{ rect{{filter:' + ' '.join(['url(#b48)'] * 100) + '}} }}</style>' + '<rect width="900" height="600" fill="teal"/>' * 50 + '</svg>',
        "morph": f'<svg {SV} width="900" height="600"><defs><filter id="mo"><feMorphology operator="dilate" radius="400"/></filter></defs>' + '<rect width="900" height="600" fill="teal" filter="url(#mo)"/>' * 400 + '</svg>',
        "cssblur": '<style>.d{filter:' + ' '.join(['blur(30px)'] * 20) + ';' + stacked + ';background:teal}</style>' + '<div class="d">x</div>' * 50,
        "backdrop": '<style>.d{backdrop-filter:blur(40px);' + stacked + '}</style>' + '<div class="d">x</div>' * 300,
    }
    for k, v in fx48.items():
        (books / f"fx48-{k}.html").write_text(f"<!doctype html><html><head><title>Effects {k}</title></head><body><h1>Effects {k}</h1>{v}<p>After the effects.</p></body></html>")
    filt = f'<svg {SV}><defs><filter id="f">' + '<feGaussianBlur stdDeviation="20"/>' * 50 + '</filter></defs></svg>'
    epub_items(books / "fx48-file.epub", "Effects From Files", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("f", "filt.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><style>.f{filter:url(filt.svg#f);' + stacked + ';background:teal}</style>' + '<div class="f">x</div>' * 300 + '<p>After the file effects.</p>'), "filt.svg": filt}, "urn:fx48-file")
    epub_items(books / "fx48-backgrounds.epub", "Heavy Backgrounds", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("h", "heavy.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1><style>.h{background:url(heavy.svg) no-repeat;background-size:contain}</style>' + "".join(f'<div class="h" style="width:{20 + i}px;height:{20 + i}px"></div>' for i in range(40)) + '<p>After the backgrounds.</p>'), "heavy.svg": heavy_svg}, "urn:fx48-backgrounds")
    # (M-247, L-485) Everyday effects kept: Inkscape's drop shadow on 200 small circles, by attribute and by class; a <use>
    # loop beside a sheet arrowhead.
    shadow = '<filter id="sh" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur in="SourceAlpha" stdDeviation="1"/><feOffset dx="1" dy="1" result="o"/><feFlood flood-color="#000" flood-opacity=".5"/><feComposite in2="o" operator="in"/><feMerge><feMergeNode/><feMergeNode in="SourceGraphic"/></feMerge></filter>'
    kept48 = (f'<svg {SV} width="400" height="200"><defs>{shadow}</defs>' + "".join(f'<circle cx="{10 + (i % 20) * 19}" cy="{10 + (i // 20) * 19}" r="5" filter="url(#sh)"/>' for i in range(200)) + '</svg>'
              f'<svg {SV} width="400" height="200"><style>.s{{filter:url(#sh2)}}</style><defs>{shadow.replace("id=\"sh\"", "id=\"sh2\"")}</defs>' + "".join(f'<circle class="s" cx="{10 + (i % 20) * 19}" cy="{10 + (i // 20) * 19}" r="5"/>' for i in range(200)) + '</svg>'
              f'<svg {SV} width="60" height="20"><style>.m{{marker-end:url(#a48)}}</style><defs><marker id="a48"><path d="M0,0 L4,2 L0,4 z"/></marker><g id="x48"><path d="M0 0L1 1"/><use href="#y48"/></g><g id="y48"><use href="#x48"/></g></defs><line class="m" stroke="black" x1="2" y1="10" x2="50" y2="10"/></svg>')
    (books / "fx48-kept.html").write_text(f"<!doctype html><html><head><title>Kept effects</title></head><body><h1>Kept</h1>{kept48}<p>After the kept effects.</p></body></html>")
    # (H-99, M-248, M-249) HTML blocks that must render; a long paragraph shown as text; 60,000 <wbr>.
    pad48 = "".join(f"Paragraph {i} of padding.\n\n" for i in range(1000))
    (books / "html-blocks.md").write_text("# HTML blocks\n\n" + pad48 + "<table>\n" + "".join(f"<tr><td>r{i}</td><td>a</td><td>b</td><td>c</td></tr>\n" for i in range(3000)) + "</table>\n\n<div>\n" + "".join(f"<p>line one<br>line two {i}</p>\n" for i in range(600)) + "</div>\n\n<!-- " + "<b>x</b>" * 12000 + " -->\n\n" + f'<svg {SV} width="100" height="10">' + '<rect width="1" height="1"/>' * 21000 + "</svg>\n\nAfter the HTML blocks.\n")
    (books / "long-fallback.md").write_text("# Long fallback\n\n" + "abcdefghijklmnopq<br>" * 40000 + "\n\nAfter the fallback.\n")
    (books / "many-wbr.md").write_text("# Many wbr\n\n" + "abc<wbr>" * 60000 + "\n\nAfter the wbr.\n")
    # (E-51) Statistics: a text of a known number of words.
    (books / "stats-words.txt").write_text("Stats\n\n" + "alpha beta gamma delta epsilon. " * 400 + "\n")
    # Round 49.
    # (H-101 to H-104, M-250) Effects the page check missed: a filter on a 1 px box with large children, or a large
    # outline; filters on ::before; a filter that grows by animation; one that a wider window turns on; a <use> of a
    # filtered rect in <defs>; large shadows.
    blur20 = "filter:" + " ".join(["blur(30px)"] * 20)
    big = "width:900px;height:600px;background:teal"
    fx49 = {
        "overflow": f'<div style="position:relative">' + f'<div style="{blur20};width:1px;height:1px;position:absolute;left:0;top:0"><div style="position:absolute;{big}"></div></div>' * 50 + '</div>',
        "outline": f'<div style="position:relative">' + f'<div style="{blur20};width:1px;height:1px;outline:600px solid teal;position:absolute;left:300px;top:300px"></div>' * 50 + '</div>',
        "pseudo": f'<style>.d::before{{content:"";position:absolute;left:0;top:0;{big};{blur20}}} .d{{position:relative}}</style>' + '<div class="d"></div>' * 50,
        "grow": f'<style>.d{{{blur20};width:1px;height:1px;position:absolute;left:0;top:0;background:teal;animation:g .1s .5s forwards}} @keyframes g{{to{{width:900px;height:600px}}}}</style><div style="position:relative">' + '<div class="d"></div>' * 50 + '</div>',
        "media": f'<style>@media (min-width:1100px){{.d{{{blur20}}}}} .d{{position:absolute;left:0;top:0;{big}}}</style><div style="position:relative">' + '<div class="d"></div>' * 50 + '</div>',
        "usedefs": f'<svg {SV} width="900" height="600"><defs><rect id="r49" width="900" height="600" fill="teal" style="{blur20}"/></defs>' + '<use href="#r49"/>' * 50 + '</svg>',
        "shadow": '<style>.d{position:absolute;left:0;top:0;' + big + ';box-shadow:' + ','.join(['0 0 300px teal'] * 60) + '}</style><div style="position:relative">' + '<div class="d"></div>' * 300 + '</div>',
    }
    for k, v in fx49.items():
        (books / f"fx49-{k}.html").write_text(f"<!doctype html><html><head><title>Effects {k}</title></head><body><h1>Effects {k}</h1>{v}<p>After the effects.</p></body></html>")
    # (H-105) A picture of 20 wide blurs shown 110 times.
    picblur = f'<svg {SV} width="900" height="600"><defs><filter id="pb">' + '<feGaussianBlur stdDeviation="100"/>' * 20 + '</filter></defs><rect width="900" height="600" fill="teal" filter="url(#pb)"/></svg>'
    epub_items(books / "fx49-picblur.epub", "Blurred Pictures", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("p", "pic.svg", "image/svg+xml", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1>' + "".join(f'<img alt="p{i}" width="{900 - i}" src="pic.svg"/>' for i in range(110)) + '<p>After the blurred pictures.</p>'), "pic.svg": picblur}, "urn:fx49-picblur")
    # (M-251) Everyday filters, kept: 80 grayscale photos, 150 cards with a drop shadow, spread over the pages.
    everyday = "<style>img.g{filter:grayscale(100%);width:600px;height:400px;display:block} .c{filter:drop-shadow(2px 2px 4px #0008);width:600px;height:300px;background:#eee;margin:20px 0}</style>" + '<img class="g" alt="" src="ok.png"/><p>Text.</p>' * 80 + '<div class="c">Card</div>' * 150
    epub_items(books / "fx49-everyday.epub", "Everyday Filters", [("c1", "c1.xhtml", "application/xhtml+xml", ""), ("ok", "ok.png", "image/png", "")], ["c1"],
               {"c1.xhtml": xhtml("One", '<h1>One</h1>' + everyday + '<p>After the everyday filters.</p>'), "ok.png": png(60, 40, (90, 90, 90))}, "urn:fx49-everyday")
    # (H-110, L-490) Short documents whose breaks a fence-like line or a tab hid.
    (books / "fence-trick-small.md").write_text("``` `\na" + "\\\n" * 9900 + "\n")
    (books / "tab-breaks-small.md").write_text("b\t  \n" * 3960)
    # Round 50.
    # (H-111 to H-114) Effects that got past the check: an escaped property name; an escaped inline animation growing
    # filtered boxes; SMIL growing filtered shapes; SVG filter lengths in a viewBox's units and in objectBoundingBox units.
    blur20e = "f\\69lter:" + " ".join(["blur(30px)"] * 20)
    fx50 = {
        "escape": f'<style>.d{{{blur20e};position:absolute;left:0;top:0;{big}}}</style><div style="position:relative">' + '<div class="d"></div>' * 50 + '</div>',
        "anim": f'<style>.d{{{blur20};width:1px;height:1px;position:absolute;left:0;top:0;background:teal}} @keyframes g{{to{{width:900px;height:600px}}}}</style><div style="position:relative">' + '<div class="d" style="\\61nimation:g .1s .5s forwards"></div>' * 50 + '</div>',
        "smil": f'<svg {SV} width="900" height="600"><defs><filter id="sm">' + '<feGaussianBlur stdDeviation="30"/>' * 20 + '</filter></defs>' + '<rect width="1" height="1" fill="teal" filter="url(#sm)"><animate attributeName="width" to="900" begin="0.5s" dur="0.1s" fill="freeze"/><animate attributeName="height" to="600" begin="0.5s" dur="0.1s" fill="freeze"/></rect>' * 50 + '</svg>',
        "viewbox": f'<svg {SV} viewBox="0 0 10 10" width="900" height="600" preserveAspectRatio="none"><defs><filter id="vb" x="0" y="0" width="1" height="1">' + '<feGaussianBlur stdDeviation="2"/>' * 20 + '</filter></defs>' + '<rect width="10" height="10" fill="teal" filter="url(#vb)"/>' * 50 + '</svg>',
        "obb": f'<svg {SV} width="900" height="600"><defs><filter id="ob" primitiveUnits="objectBoundingBox" x="0" y="0" width="1" height="1">' + '<feGaussianBlur stdDeviation="0.2"/>' * 20 + '</filter></defs>' + '<rect width="900" height="600" fill="teal" filter="url(#ob)"/>' * 50 + '</svg>',
        # (M-253) Drop shadows moved back from later columns onto the first, each within budget on its own.
        "offset": '<style>.d{break-before:column;width:600px;height:400px;background:teal}</style>' + "".join(f'<div class="d" style="filter:drop-shadow(-{k * 1100}px 0 20px teal) blur(30px) blur(30px)"></div>' for k in range(1, 21)),
        # (M-254) A condition outside the reader's own list.
        "mq": f'<style>@media (prefers-reduced-transparency: reduce){{.d{{{blur20}}}}} .d{{position:absolute;left:0;top:0;{big}}}</style><div style="position:relative">' + '<div class="d"></div>' * 50 + '</div>',
        # (M-255) Everyday soft art: 300 ellipses, each with a small blur, all kept.
        "soft": f'<svg {SV} width="900" height="600"><defs><filter id="so"><feGaussianBlur stdDeviation="3"/></filter></defs>' + "".join(f'<ellipse cx="{20 + (i % 30) * 29}" cy="{20 + (i // 30) * 55}" rx="14" ry="22" fill="teal" filter="url(#so)"/>' for i in range(300)) + '</svg>',
        # (L-492) A page waiting on a slow picture.
        "slowpic": '<p>Text before the picture.</p><img alt="slow" src="slow50.png" width="100" height="100"/>',
    }
    for k, v in fx50.items():
        (books / f"fx50-{k}.html").write_text(f"<!doctype html><html><head><title>Effects {k}</title></head><body><h1>Effects {k}</h1>{v}<p>After the effects.</p></body></html>")
    (books / "slow50.png").write_bytes(png(10, 10, (200, 0, 0)))
    # (L-500) Statistics: words hidden by the page's own style aren't counted.
    (books / "stats-hidden.html").write_text("<!doctype html><html><head><title>Hidden</title></head><body><p>one two three four five</p><p style=\"display: none\">hidden hidden hidden</p><div style=\"DISPLAY:NONE\"><p>gone gone</p></div></body></html>")
    # Round 51.
    # (H-117) Effects a forced-colors media query turns on; (H-118) 79 small blurs, and the same scaled up ten times;
    # (M-258) a long boxed section with a shadow, kept; (L-504) a page whose only backslash is in a quoted string.
    fx51 = {
        "fc": f'<style>@media (forced-colors: active){{.d{{{blur20}}}}} .d{{position:absolute;left:0;top:0;{big}}}</style><div style="position:relative">' + '<div class="d"></div>' * 50 + '</div>',
        "cheap": f'<div style="{big};filter:' + ' '.join(['blur(7px)'] * 79) + '"></div>',
        "cheapscale": '<div style="width:90px;height:60px;background:teal;transform:scale(10);transform-origin:0 0;filter:' + ' '.join(['blur(7px)'] * 79) + '"></div>',
        "tall": '<div class="box" style="box-shadow:0 0 12px rgba(0,0,0,.4);padding:1em">' + "".join(f"<p>Paragraph {i} of a long boxed section, with enough words to fill a line or two of the column.</p>" for i in range(1500)) + '</div>',
        "quote": '<style>q:before{content:"\\201C"} q:after{content:"\\201D"}</style><p>She said <q>hello</q>.</p>',
    }
    for k, v in fx51.items():
        (books / f"fx51-{k}.html").write_text(f"<!doctype html><html><head><title>Effects {k}</title></head><body><h1>Effects {k}</h1>{v}<p>After the effects.</p></body></html>")
    # Round 52 (the blunter approach). (H-122) an escaped name between two comments' quotes; (H-125) a :hover rule widening
    # a container whose query adds filters; (H-126) light-dark() with a style container query; (H-127) chained drop
    # shadows, CSS and SVG; (H-128) many elements with a huge spread; and a page whose hover and container styling goes.
    fx52 = {
        "comment": '<style>/* " */ .d{f\\69lter:' + " ".join(["blur(30px)"] * 20) + f';position:absolute;left:0;top:0;{big}}} /* " */</style><div style="position:relative">' + '<div class="d"></div>' * 50 + '</div>',
        "hover": '<style>.c{container-type:inline-size;width:100px} html:hover .c{width:900px} @container (min-width:500px){.d{' + blur20 + '}} .d{width:900px;height:600px;background:teal}</style><div class="c">' + '<div class="d"></div>' * 50 + '</div>',
        "lightdark": "<style>@property --c{syntax:'<color>';inherits:true;initial-value:red} .c{color-scheme:light dark;--c:light-dark(rgb(0,128,0),rgb(0,0,255));container-name:k} @container k style(--c: rgb(0, 0, 255)){.d{" + blur20 + "}} .d{width:900px;height:600px;background:teal}</style><div class=\"c\">" + '<div class="d"></div>' * 50 + '</div>',
        "dropchain": '<div style="width:2px;height:2px;background:red;filter:' + ' '.join(['drop-shadow(0 0 0 red)'] * 30) + '"></div>',
        "svgchain": f'<svg {SV} width="200" height="200"><defs><filter id="dc">' + '<feDropShadow dx="0" dy="0" stdDeviation="0"/>' * 30 + '</filter></defs><rect width="2" height="2" fill="red" filter="url(#dc)"/></svg>',
        "spread": '<p>' + '<i style="box-shadow:0 0 0 999999px red">x</i>' * 20000 + '</p>',
    }
    for k, v in fx52.items():
        (books / f"fx52-{k}.html").write_text(f"<!doctype html><html><head><title>Effects {k}</title></head><body><h1>Effects {k}</h1>{v}<p>After the effects.</p></body></html>")
    (books / "stats-hidden-pic.html").write_text('<!doctype html><html><head><title>Hidden pictures</title></head><body><p>one two</p><svg style="display:none"><rect width="1" height="1"/></svg><div hidden><img alt="" src="slow50.png"></div><img alt="" src="slow50.png"></body></html>')
    # Round 53 (the firmer cap). (H-129) effects behind details[open] and @scope (:hover); (H-130) a popover; (H-131)
    # glyphs overflowing a zero-height box with an SVG filter; (H-132) ::selection text shadows; (M-263) link colours in
    # a list with :hover kept.
    svgf20 = f'<svg {SV} width="0" height="0" style="position:absolute"><filter id="f20">' + '<feGaussianBlur stdDeviation="30"/>' * 20 + '</filter></svg>'
    fx53 = {
        "open": f'<style>details[open] ~ .d{{{blur20}}} .d{{width:900px;height:600px;background:teal}}</style><details><summary>More</summary>x</details>' + '<div class="d"></div>' * 50,
        "scope": f'<style>@scope (html:hover){{.d{{{blur20}}}}} .d{{width:900px;height:600px;background:teal}}</style>' + '<div class="d"></div>' * 50,
        "popover": f'{svgf20}<button popovertarget="pp">Open</button><div popover id="pp">' + '<div style="width:900px;height:600px;background:teal;filter:url(#f20)"></div>' * 50 + '</div>',
        "glyphs": f'{svgf20}' + '<div style="height:0;line-height:0;font-size:500px;filter:url(#f20)">&#9608;&#9608;</div>' * 20,
        "selection": '<style>::selection{text-shadow:' + ','.join(['0 0 100px red'] * 200) + '}</style><p id="sel">' + 'zebra words in a row ' * 300 + '</p>',
        "links": '<style>a:link, a:visited, a:hover, a:active{color:rgb(0,128,0)} p.x, p.x:hover{color:rgb(200,0,0)}</style><p class="x">Red <a href="#top">green link</a></p>',
    }
    for k, v in fx53.items():
        (books / f"fx53-{k}.html").write_text(f"<!doctype html><html><head><title>Effects {k}</title></head><body><h1 id=\"top\">Effects {k}</h1>{v}<p>After the effects.</p></body></html>")
    print(f"Built {SITE}")


if __name__ == "__main__":
    main()
