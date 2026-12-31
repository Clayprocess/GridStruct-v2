const stable = 'https://downloads.clayclay.cc/stable/';
const headers = {'Cache-Control': 'no-store'};
const upstream = {redirect: 'error', cf: {cacheTtl: 0, cacheEverything: false}};

export default {
  async fetch(request, env) {
    const {pathname} = new URL(request.url);
    const installer = pathname === '/download/installer' || pathname === '/download/installer/';
    const portable = pathname === '/download/portable' || pathname === '/download/portable/';
    if (!installer && !portable && pathname !== '/download' && pathname !== '/download/') {
      return env.ASSETS.fetch(request);
    }
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return new Response(null, {status: 405, headers: {...headers, Allow: 'GET, HEAD'}});
    }
    try {
      const response = await fetch(stable + 'manifest.json', upstream);
      if (response.status !== 200) throw new Error('清单不可用');
      const {version} = await response.json();
      if (typeof version !== 'string' || !/^\d+\.\d+\.\d+$/.test(version)) throw new Error('无效的稳定版本');
      const prefix = `${stable}GridStruct-V2-v${version}-`;
      let location = prefix + 'portable.zip';
      if (installer) {
        // 旧版本只有 ZIP。仅在明确缺少安装包时回退，不把网络故障当作缺包。
        const setup = prefix + 'Setup.exe';
        const probe = await fetch(setup, {...upstream, method: 'HEAD'});
        if (probe.status === 200) location = setup;
        else if (probe.status !== 404) throw new Error('安装包不可用');
      }
      return new Response(null, {status: 302, headers: {...headers, Location: location}});
    } catch {
      return new Response(null, {status: 503, headers});
    }
  }
};
