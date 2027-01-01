// The look of an application's pages: a style sheet of its own and the files it uses. The
// application gives files, never markup or script: the pages are made here, and the files are
// served from this origin (so the Content-Security-Policy stays as strict as it is).

import { AuthError } from './auth.js';
import { sha256 } from './crypto.js';

export const LIMITS = { files: 64, fileBytes: 512 * 1024, totalBytes: 2 * 1024 * 1024 };
export const BRAND_LANGUAGES = ['en', 'hu'];
export const STYLE_FILE = 'style.css';

const TYPES = {
  css: 'text/css; charset=utf-8',
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  webp: 'image/webp',
  gif: 'image/gif',
  svg: 'image/svg+xml',
  ico: 'image/x-icon',
  woff: 'font/woff',
  woff2: 'font/woff2',
  ttf: 'font/ttf',
  otf: 'font/otf',
};
const IMAGES = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg', 'ico']);
const PATH = /^[A-Za-z0-9_-][A-Za-z0-9._-]*(\/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$/;

const startsWith = (data, bytes, at = 0) => bytes.every((b, i) => data[at + i] === b);
const ascii = (text) => [...text].map((c) => c.charCodeAt(0));

// What the first bytes of a file must look like (the extension alone is not believed).
const MAGIC = {
  png: (d) => startsWith(d, [0x89, 0x50, 0x4e, 0x47]),
  jpg: (d) => startsWith(d, [0xff, 0xd8, 0xff]),
  jpeg: (d) => startsWith(d, [0xff, 0xd8, 0xff]),
  gif: (d) => startsWith(d, ascii('GIF8')),
  webp: (d) => startsWith(d, ascii('RIFF')) && startsWith(d, ascii('WEBP'), 8),
  ico: (d) => startsWith(d, [0, 0, 1, 0]),
  woff: (d) => startsWith(d, ascii('wOFF')),
  woff2: (d) => startsWith(d, ascii('wOF2')),
  ttf: (d) => startsWith(d, [0, 1, 0, 0]) || startsWith(d, ascii('true')),
  otf: (d) => startsWith(d, ascii('OTTO')),
};

/** Whether ``path`` is a file name this module could have stored (no parent directories). */
export function isBrandPath(path) {
  return typeof path === 'string' && path.length <= 120 && PATH.test(path) && !path.split('/').includes('..');
}

const bad = (message) => new AuthError(message, 'bad_brand');

export function extensionOf(path) {
  const at = path.lastIndexOf('.');
  return at < 0 ? '' : path.slice(at + 1).toLowerCase();
}

function checkText(path, data) {
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(data);
  } catch {
    throw bad(`${path} is not UTF-8 text.`);
  }
  if (text.includes('\0')) throw bad(`${path} is not text.`);
  return text;
}

function checkSvg(path, text) {
  if (!/<svg[\s>]/i.test(text)) throw bad(`${path} is not an SVG image.`);
  // A script in an image does not run where the image is used, and the policy forbids it where
  // it is opened; these are refused all the same.
  if (/<script|<foreignObject|\son[a-z]+\s*=|javascript:|<!ENTITY/i.test(text)) {
    throw bad(`${path}: an SVG with a script, a foreign object or an event handler is not accepted.`);
  }
}

/**
 * Checks a set of files (``[{ path, data }]``, data a Buffer) and returns them with their content
 * type and hash. Throws an ``AuthError`` (code ``bad_brand``) saying what is wrong.
 */
export function checkFiles(files) {
  if (!Array.isArray(files)) throw bad('The files must be a list.');
  if (files.length > LIMITS.files) throw bad(`At most ${LIMITS.files} files are accepted.`);
  const seen = new Set();
  let total = 0;
  const out = [];
  for (const { path, data } of files) {
    if (!isBrandPath(path)) {
      throw bad(`Not a usable file name: ${String(path).slice(0, 60)}`);
    }
    if (seen.has(path.toLowerCase())) throw bad(`The file ${path} is there twice.`);
    seen.add(path.toLowerCase());
    const extension = extensionOf(path);
    if (!(extension in TYPES)) {
      throw bad(`${path}: the file type is not accepted (${Object.keys(TYPES).join(', ')}).`);
    }
    if (!Buffer.isBuffer(data)) throw bad(`${path} has no content.`);
    if (data.length === 0) throw bad(`${path} is empty.`);
    if (data.length > LIMITS.fileBytes) throw bad(`${path} is larger than ${LIMITS.fileBytes / 1024} KB.`);
    total += data.length;
    if (total > LIMITS.totalBytes) throw bad(`The files together are larger than ${LIMITS.totalBytes / 1024 / 1024} MB.`);
    if (extension === 'css') checkText(path, data);
    else if (extension === 'svg') checkSvg(path, checkText(path, data));
    else if (!MAGIC[extension](data)) throw bad(`${path} is not a real ${extension.toUpperCase()} file.`);
    out.push({ path, data, contentType: TYPES[extension], sha256: sha256(data) });
  }
  return out;
}

/** The settings that are not files: what is kept in ``clients.brand``. Unknown keys are refused. */
export function checkMeta(meta, files = null) {
  if (meta === null || typeof meta !== 'object' || Array.isArray(meta)) throw bad('The settings must be an object.');
  const allowed = new Set(['base', 'logo', 'tagline', 'defaultLanguage', 'homepage']);
  for (const key of Object.keys(meta)) if (!allowed.has(key)) throw bad(`Unknown setting: ${key}`);
  const out = {};
  if ('base' in meta) {
    if (!['default', 'none'].includes(meta.base)) throw bad('base is "default" or "none".');
    out.base = meta.base;
  }
  if ('logo' in meta) {
    if (meta.logo !== null) {
      if (typeof meta.logo !== 'string' || !IMAGES.has(extensionOf(meta.logo))) throw bad('The logo must be an image file.');
      if (files && !files.some((f) => f.path === meta.logo)) throw bad(`The logo file ${meta.logo} is not among the files.`);
    }
    out.logo = meta.logo;
  }
  if ('tagline' in meta) {
    const tagline = meta.tagline ?? {};
    if (typeof tagline !== 'object' || Array.isArray(tagline)) throw bad('The tagline is an object: {"en": "...", "hu": "..."}.');
    const clean = {};
    for (const [lang, text] of Object.entries(tagline)) {
      if (!BRAND_LANGUAGES.includes(lang)) throw bad(`The tagline language must be ${BRAND_LANGUAGES.join(' or ')}, not ${lang}.`);
      if (typeof text !== 'string' || text.length > 120 || /[\u0000-\u001f\u007f]/.test(text)) {
        throw bad('A tagline is a line of text of at most 120 characters.');
      }
      if (text.trim()) clean[lang] = text.trim();
    }
    out.tagline = clean;
  }
  if ('defaultLanguage' in meta) {
    if (meta.defaultLanguage !== null && !BRAND_LANGUAGES.includes(meta.defaultLanguage)) {
      throw bad(`The default language is ${BRAND_LANGUAGES.join(' or ')}.`);
    }
    out.defaultLanguage = meta.defaultLanguage;
  }
  if ('homepage' in meta) {
    if (meta.homepage !== null) {
      let url;
      try {
        url = new URL(meta.homepage);
      } catch {
        throw bad(`Not a valid address: ${meta.homepage}`);
      }
      const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
      if (url.protocol !== 'https:' && !(url.protocol === 'http:' && local)) throw bad('The homepage must be an https address.');
      if (url.hash || url.username || url.password) throw bad('The homepage must not have a fragment or a login.');
    }
    out.homepage = meta.homepage;
  }
  return out;
}

/** A short identifier of the whole look: changes when a setting or a file does. */
export function versionOf(meta, files) {
  const list = [...files].sort((a, b) => (a.path < b.path ? -1 : 1)).map((f) => `${f.path}:${f.sha256}`);
  return sha256(JSON.stringify([meta, list])).slice(0, 12);
}
