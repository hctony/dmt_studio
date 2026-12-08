const fs = require('node:fs/promises');
const path = require('node:path');
const {randomUUID} = require('node:crypto');

const CONFIG_NAME = 'bug-report-config.json';
const DEFAULT_REPO = 'hctony/dmt_studio_bug_reports';
const MAX_REPORT_BYTES = 2 * 1024 * 1024;
const MAX_DIMENSION = 1920;
const repoPattern = /^[a-z0-9][a-z0-9-]{0,38}\/[a-z0-9_][a-z0-9_.-]{0,99}$/i;
const failure = (code, status = 400) => Object.assign(new Error(code), {status});

async function captureScreenshot(contents) {
 const image = await contents.capturePage();
 if (image.isEmpty()) throw failure('BUG_REPORT_EMPTY_IMAGE');
 const {width, height} = image.getSize();
 const screenshot = Math.max(width, height) > MAX_DIMENSION
  ? image.resize(width >= height ? {width: MAX_DIMENSION} : {height: MAX_DIMENSION})
  : image;
 return screenshot.toJPEG(82);
}

function validJpeg(data) {
 if (!Buffer.isBuffer(data) || data.length < 8 || data.length > MAX_REPORT_BYTES ||
     data.readUInt16BE(0) !== 0xffd8 || data.readUInt16BE(data.length - 2) !== 0xffd9) return false;
 // Bound dimensions before handing a LAN client's bytes to the image decoder.
 for (let offset = 2; offset + 4 < data.length;) {
  if (data[offset++] !== 0xff) return false;
  while (data[offset] === 0xff) offset++;
  const marker = data[offset++];
  if ((marker >= 0xd0 && marker <= 0xda) || offset + 2 > data.length) return false;
  const length = data.readUInt16BE(offset);
  if (length < 2 || offset + length > data.length) return false;
  if (marker === 0xc0 || marker === 0xc1 || marker === 0xc2) {
   if (length < 8) return false;
   const height = data.readUInt16BE(offset + 3), width = data.readUInt16BE(offset + 5);
   return width > 0 && width <= MAX_DIMENSION && height > 0 && height <= MAX_DIMENSION;
  }
  offset += length;
 }
 return false;
}

class BugReports {
 constructor({root, storage, nativeImage, fetcher = fetch}) {
  this.file = path.join(root, CONFIG_NAME);
  this.storage = storage;
  this.nativeImage = nativeImage;
  this.fetcher = fetcher;
  this.config = null;
  this.sending = new Set();
  this.queue = Promise.resolve();
  this.configuring = false;
 }

 async initialize() {
  try {
   const {repo, encryptedToken} = JSON.parse(await fs.readFile(this.file, 'utf8'));
   if (typeof repo === 'string' && repoPattern.test(repo) && typeof encryptedToken === 'string' && encryptedToken) {
    this.config = {repo, encryptedToken};
   }
  } catch (error) {
   if (error.code !== 'ENOENT' && !(error instanceof SyntaxError)) throw error;
  }
 }

 get busy() {return this.configuring || this.sending.size > 0;}
 status() {return {repo: this.config?.repo ?? DEFAULT_REPO, configured: !!this.config};}

 async token(config) {
  if (!config?.encryptedToken) throw failure('BUG_REPORT_NOT_CONFIGURED', 503);
  try {
   const {result} = await this.storage.decryptStringAsync(Buffer.from(config.encryptedToken, 'base64'));
   return result;
  } catch {
   throw failure('BUG_REPORT_TOKEN_INVALID', 503);
  }
 }

 async github(endpoint, token, payload) {
  let response;
  try {
   response = await this.fetcher('https://api.github.com' + endpoint, {
    method: payload ? 'PUT' : 'GET',
    headers: {
     Accept: 'application/vnd.github+json', Authorization: 'Bearer ' + token,
     'Content-Type': 'application/json', 'User-Agent': 'DMT-Analysis-Studio',
    },
    redirect: 'error',
    signal: AbortSignal.timeout(20000),
    body: payload ? JSON.stringify(payload) : undefined,
   });
  } catch {
   throw failure('BUG_REPORT_GITHUB_UNREACHABLE', 502);
  }
  if (!response.ok) {
   if ([401, 403, 404].includes(response.status)) throw failure('BUG_REPORT_GITHUB_PERMISSION', 502);
   throw failure('BUG_REPORT_GITHUB_FAILED', 502);
  }
  return response.json();
 }

 async ensurePrivate(repo, token) {
  const info = await this.github('/repos/' + repo, token);
  if (info.private !== true) throw failure('BUG_REPORT_PRIVATE_REPO_REQUIRED');
 }

 async configure({repo, token}) {
  if (this.busy) throw failure('BUG_REPORT_BUSY', 409);
  if (typeof repo !== 'string' || !repoPattern.test(repo.trim())) throw failure('BUG_REPORT_INVALID_REPO');
  repo = repo.trim();
  this.configuring = true;
  const temporary = this.file + '.' + randomUUID() + '.tmp';
  try {
   const secret = typeof token === 'string' && token.trim() ? token.trim() : await this.token(this.config);
   if (!/^github_pat_[a-z0-9_]{10,248}$/i.test(secret)) throw failure('BUG_REPORT_TOKEN_INVALID');
   if (!await this.storage.isAsyncEncryptionAvailable()) throw failure('BUG_REPORT_STORAGE_UNAVAILABLE');
   await this.ensurePrivate(repo, secret);
   const encryptedToken = (await this.storage.encryptStringAsync(secret)).toString('base64');
   const config = {repo, encryptedToken};
   await fs.writeFile(temporary, JSON.stringify(config), {mode: 0o600});
   await fs.rename(temporary, this.file);
   this.config = config;
   return this.status();
  } finally {
   this.configuring = false;
   await fs.unlink(temporary).catch(() => {});
  }
 }

 async submit(bytes, sender) {
  const config = this.config;
  if (!config) throw failure('BUG_REPORT_NOT_CONFIGURED', 503);
  if (this.configuring || this.sending.has(sender)) throw failure('BUG_REPORT_BUSY', 409);
  if (!validJpeg(bytes)) throw failure('BUG_REPORT_INVALID_IMAGE');
  const image = this.nativeImage.createFromBuffer(bytes);
  if (image.isEmpty()) throw failure('BUG_REPORT_INVALID_IMAGE');
  const jpeg = image.toJPEG(82);
  if (jpeg.length > MAX_REPORT_BYTES) throw failure('BUG_REPORT_INVALID_IMAGE');
  this.sending.add(sender);
  try {
   const upload = this.queue.then(async () => {
    const token = await this.token(config);
    await this.ensurePrivate(config.repo, token);
    const day = new Date().toISOString().slice(0, 10);
    const id = day + '-' + randomUUID().slice(0, 13);
    await this.github('/repos/' + config.repo + '/contents/screenshots/' + day + '/' + id + '.jpg', token, {
     message: 'Add DMT Studio bug screenshot ' + id,
     content: jpeg.toString('base64'),
    });
    return {id};
   });
   this.queue = upload.catch(() => {});
   return await upload;
  } finally {
   this.sending.delete(sender);
  }
 }
}

module.exports = {BugReports, CONFIG_NAME, MAX_REPORT_BYTES, captureScreenshot};
