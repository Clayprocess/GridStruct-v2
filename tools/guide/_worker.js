const stable = 'https://downloads.clayclay.cc/stable/';
const headers = {'Cache-Control': 'no-store'};
export default {
  async fetch(request, env) {
    const {pathname} = new URL(request.url);
    if (pathname !== '/download' && pathname !== '/download/') return env.ASSETS.fetch(request);
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return new Response(null, {status: 405, headers: {...headers, Allow: 'GET, HEAD'}});
    }
    try {
      const response = await fetch(stable + 'manifest.json', {redirect: 'error', cf: {cacheTtl: 0, cacheEverything: false}});
      if (response.status !== 200) throw new Error('清单不可用');
      const {portable, version} = await response.json();
      let url = portable?.url;
      if (url === undefined) {
        if (typeof version !== 'string' || !/^\d+\.\d+\.\d+$/.test(version)) throw new Error('无效的稳定版本');
        url = `${stable}GridStruct-V2-v${version}-portable.zip`;
      } else if (typeof url !== 'string' || url.includes('..') ||
                 !/^https:\/\/downloads\.clayclay\.cc\/stable\/[A-Za-z0-9._-]+\.zip$/.test(url)) {
        throw new Error('无效的便携包地址');
      }
      return new Response(null, {status: 302, headers: {...headers, Location: url}});
    } catch {
      return new Response(null, {status: 503, headers});
    }
  }
};
