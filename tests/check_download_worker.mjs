import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';

const {default: worker} = await import(pathToFileURL(process.argv[2]));
const host = 'https://gridstruct.clayclay.cc';
const stable = 'https://downloads.clayclay.cc/stable/';
const manifest = stable + 'manifest.json';
const setup = stable + 'GridStruct-V2-v1.2.3-Setup.exe';
const zip = stable + 'GridStruct-V2-v1.2.3-portable.zip';
const current = JSON.stringify({version: '1.2.3'});
const offline = () => { throw new Error('offline'); };
const calls = [];
let upstream;
globalThis.fetch = async (url, options) => {
  calls.push([url, options]);
  return upstream(url);
};

async function check(method, path, status, location = null, probe = null) {
  calls.length = 0;
  const response = await worker.fetch(new Request(host + path, {method}), {});
  assert.equal(response.status, status);
  assert.equal(response.headers.get('Cache-Control'), 'no-store');
  assert.equal(response.headers.get('Location'), location);
  assert.equal(response.headers.get('Allow'), status === 405 ? 'GET, HEAD' : null);
  const expected = status === 405 ? [] : [[manifest, 'GET']];
  if (probe) expected.push([probe, 'HEAD']);
  assert.deepEqual(calls.map(([url, options]) => [url, options.method ?? 'GET']), expected);
  for (const [, options] of calls) {
    assert.equal(options.body, undefined);
    assert.equal(options.redirect, 'error');
    assert.deepEqual(options.cf, {cacheTtl: 0, cacheEverything: false});
  }
}

for (const method of ['GET', 'HEAD']) {
  for (const suffix of ['', '/', '?source=guide']) {
    for (const status of [200, 404]) {
      upstream = url => url === manifest ? new Response(current) : new Response(null, {status});
      await check(method, '/download' + suffix, 302, zip);
      await check(method, '/download/portable' + suffix, 302, zip);
      await check(method, '/download/installer' + suffix, 302, status === 200 ? setup : zip, setup);
    }
  }
}
for (const path of ['/download', '/download/', '/download/installer', '/download/installer/',
                    '/download/portable', '/download/portable/']) {
  await check('POST', path, 405);
  await check('OPTIONS', path, 405);
  for (const body of ['{}', 'null', '{', JSON.stringify({portable: {url: zip}})]) {
    upstream = () => new Response(body);
    await check('HEAD', path, 503);
  }
  for (const status of [206, 302, 404, 500]) {
    upstream = () => new Response(current, {status});
    await check('GET', path, 503);
  }
  upstream = offline;
  await check('GET', path, 503);
}
for (const status of [204, 206, 301, 403, 500, null]) {
  upstream = url => url === manifest ? new Response(current) : status ? new Response(null, {status}) : offline();
  await check('GET', '/download', 302, zip);
  await check('HEAD', '/download/portable/', 302, zip);
  await check('GET', '/download/installer', 503, null, setup);
}
for (const version of [null, 1, ['0.5.4'], '', '1', '1.2', '1.2.3.4', 'v0.5.4', '0.5.4-rc.3',
                       '0.5.4-beta.1', ' 0.5.4', '0.5.4\n', '０.５.４', '../0.5.4', '0.5.4?x=1']) {
  upstream = () => new Response(JSON.stringify({version}));
  await check('GET', '/download', 503);
  await check('GET', '/download/installer', 503);
  await check('HEAD', '/download/portable', 503);
}
// 只用版本号拼出固定自有域名，不接受清单或请求提供的跳转目标。
for (const url of ['https://github.com/sample.zip', 'https://downloads.clayclay.cc.evil.example/stable/a.zip',
                   stable + '../a.zip', stable + 'other.zip']) {
  upstream = () => new Response(JSON.stringify({version: '1.2.3', portable: {url}, installer: {url}}));
  await check('GET', '/download?url=' + url, 302, zip);
  await check('GET', '/download/portable', 302, zip);
  await check('GET', '/download/installer?url=' + url, 302, setup, setup);
}
const previous = stable + 'GridStruct-V2-v0.5.4-';
upstream = url => url === manifest ? new Response('{"version":"0.5.4"}') : new Response(null, {status: 404});
await check('GET', '/download', 302, previous + 'portable.zip');
await check('GET', '/download/installer', 302, previous + 'portable.zip', previous + 'Setup.exe');

calls.length = 0;
for (const path of ['/', '/guide', '/favicon.ico', '/download/other', '/download/installer/more',
                    '/download/portable/more', '/downloads']) {
  const request = new Request(host + path);
  const asset = new Response('static');
  const env = {ASSETS: {fetch(input) { assert.equal(input, request); return asset; }}};
  assert.equal(await worker.fetch(request, env), asset);
}
assert.equal(calls.length, 0);
