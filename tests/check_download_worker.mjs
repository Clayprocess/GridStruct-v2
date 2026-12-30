import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';

const {default: worker} = await import(pathToFileURL(process.argv[2]));
const host = 'https://gridstruct.clayclay.cc';
const stable = 'https://downloads.clayclay.cc/stable/';
const zip = stable + 'GridStruct-V2-v1.2.3-portable.zip';
const manifest = url => JSON.stringify({portable: {url}});
const calls = [];
let upstream;
globalThis.fetch = async (url, options) => {
  calls.push([url, options]);
  return upstream();
};

async function check(method, path, status) {
  calls.length = 0;
  const response = await worker.fetch(new Request(host + path, {method}), {});
  assert.equal(response.status, status);
  assert.equal(response.headers.get('Cache-Control'), 'no-store');
  assert.equal(response.headers.get('Location'), status === 302 ? zip : null);
  assert.equal(response.headers.get('Allow'), status === 405 ? 'GET, HEAD' : null);
  assert.equal(calls.length, status === 405 ? 0 : 1);
  if (calls.length) {
    const [[url, options]] = calls;
    assert.equal(url, stable + 'manifest.json');
    assert.equal(options.method ?? 'GET', 'GET');
    assert.equal(options.body, undefined);
    assert.deepEqual(options.cf, {cacheTtl: 0, cacheEverything: false});
  }
}

upstream = () => new Response(manifest(zip));
await check('GET', '/download?source=guide', 302);
await check('HEAD', '/download/', 302);
await check('POST', '/download', 405);
await check('OPTIONS', '/download/', 405);

for (const url of [null, 1, [zip], 'https://github.com/sample.zip', 'http://downloads.clayclay.cc/stable/a.zip',
                   'https://downloads.clayclay.cc.evil.example/stable/a.zip', 'https://downloads.clayclay.cc/beta/a.zip',
                   ...['../a.zip', 'a..b.zip', 'a b.zip', 'a.zip\n', 'a.exe', 'a.zip?x=.zip', 'a#b.zip',
                       '%2e%2e/a.zip', 'a\\b.zip'].map(name => stable + name)]) {
  upstream = () => new Response(manifest(url));
  await check('GET', '/download', 503);
}
for (const body of ['{}', 'null', '{']) {
  upstream = () => new Response(body);
  await check('HEAD', '/download/', 503);
}
for (const status of [206, 302, 404, 500]) {
  upstream = () => new Response(manifest(zip), {status});
  await check('GET', '/download', 503);
}
upstream = () => { throw new Error('offline'); };
await check('GET', '/download', 503);

calls.length = 0;
for (const path of ['/', '/guide', '/favicon.ico', '/download/other', '/downloads']) {
  const request = new Request(host + path);
  const asset = new Response('static');
  const env = {ASSETS: {fetch(input) { assert.equal(input, request); return asset; }}};
  assert.equal(await worker.fetch(request, env), asset);
}
assert.equal(calls.length, 0);
