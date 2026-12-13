import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { invoke } from '../client.mjs';

test('HTTP MCP enforces auth, exact discovery, parameter bounds and upstream failure semantics', async () => {
  const { createApp } = await import('../server.mjs');
  const requests = [];
  let upstreamStatus = 200;
  let business = { datas: [{ symbol: 'TEST', value: 12 }], code_count: 1 };
  const upstream = createServer(async (req, res) => {
    let body = ''; for await (const chunk of req) body += chunk;
    requests.push({ url: req.url, headers: req.headers, body: JSON.parse(body) });
    res.writeHead(upstreamStatus, { 'Content-Type': 'application/json', 'Retry-After': '2' });
    res.end(JSON.stringify(business));
  });
  await new Promise(resolve => upstream.listen(0, '127.0.0.1', resolve));
  const app = createApp({ token: 'internal-test-token', apiKey: 'upstream-secret',
    baseUrl: `http://127.0.0.1:${upstream.address().port}`, timeoutMs: 1000 });
  await new Promise(resolve => app.listen(0, '127.0.0.1', resolve));
  const endpoint = `http://127.0.0.1:${app.address().port}/mcp`;
  const rpc = async (method, params, token = 'internal-test-token') => {
    const response = await fetch(endpoint, { method: 'POST', headers: { Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params }) });
    return { status: response.status, body: await response.json() };
  };
  try {
    assert.equal((await rpc('tools/list', {}, 'wrong')).status, 401);
    const init = await rpc('initialize', { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'test', version: '1' } });
    assert.equal(init.body.result.serverInfo.name, 'iwencai');
    const listed = (await rpc('tools/list', {})).body.result.tools;
    assert.equal(listed.length, 25);
    assert.equal(new Set(listed.map(x => x.name)).size, 25);
    for (const tool of listed) {
      business = tool.name.startsWith('search_') ? { data: [] } : { datas: [] };
      const result = (await rpc('tools/call', { name: tool.name, arguments: { query: '测试' } })).body.result;
      assert.equal(result.isError, false, tool.name);
    }
    assert.equal(requests.length, 25);
    assert.equal(requests[0].headers.authorization, 'Bearer upstream-secret');
    assert.equal(requests[0].headers['x-claw-trace-id'].length, 64);
    assert.equal(requests.at(-1).body.channels[0], 'report');
    assert.equal((await rpc('tools/call', { name: 'query_market_data', arguments: { query: 'x', limit: '1001' } })).body.result.isError, true);
    assert.equal(requests.length, 25);
    for (const [status, code] of [[401, 'permission_denied'], [402, 'quota_exceeded'], [429, 'rate_limited'], [503, 'upstream_unavailable']]) {
      upstreamStatus = status;
      const result = (await rpc('tools/call', { name: 'query_market_data', arguments: { query: 'x' } })).body.result;
      assert.equal(result.isError, true);
      assert.equal(JSON.parse(result.content[0].text).gateway_error.code, code);
      assert.ok(!JSON.stringify(result).includes('upstream-secret'));
    }
    upstreamStatus = 200; business = { success: false, message: 'sensitive upstream text' };
    const result = (await rpc('tools/call', { name: 'query_market_data', arguments: { query: 'x' } })).body.result;
    assert.equal(result.isError, true);
    assert.ok(!JSON.stringify(result).includes('sensitive upstream text'));
  } finally {
    await Promise.all([new Promise(r => app.close(r)), new Promise(r => upstream.close(r))]);
  }
});

test('bounded upstream execution cancels timeout and rejects oversized or malformed results', async () => {
  let mode = 'timeout';
  const upstream = createServer((req,res) => {
    if (mode === 'timeout') return;
    res.writeHead(200, {'Content-Type':'application/json'});
    res.end(mode === 'large' ? JSON.stringify({data:'x'.repeat(8*1024*1024)}) : 'invalid-json');
  });
  await new Promise(r=>upstream.listen(0,'127.0.0.1',r));
  const options={apiKey:'fixture',baseUrl:`http://127.0.0.1:${upstream.address().port}`,timeoutMs:100};
  try {
    for (const [next, expected] of [['timeout','upstream_timeout'],['large','payload_too_large'],['invalid','contract_violation']]) {
      mode=next;
      options.timeoutMs = mode === 'timeout' ? 100 : 5000;
      await assert.rejects(invoke({skillId:'fixture'}, {query:'sample'}, options), e=>e.code===expected);
    }
    const controller=new AbortController(); controller.abort();
    await assert.rejects(invoke({skillId:'fixture'}, {query:'sample'}, options, controller.signal), e=>e.code==='cancelled');
  } finally {upstream.closeAllConnections(); await new Promise(r=>upstream.close(r));}
});
