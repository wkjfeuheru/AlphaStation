import { createServer } from 'node:http';
import { timingSafeEqual } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import { z } from 'zod';
import { GatewayError, invoke } from './client.mjs';

const catalog = JSON.parse(readFileSync(new URL('../../src/finance_multiagent/application/sources/iwencai_tools.json', import.meta.url), 'utf8'));
const positive = max => z.string().regex(/^[1-9]\d*$/).max(6).refine(v => Number(v) <= max);
const query = z.string().trim().min(1).max(2000);

function researchServer(options, signal) {
  const server = new McpServer({ name: 'iwencai', version: '0.2.1-http.1' });
  for (const tool of catalog) {
    server.registerTool(tool.name, { title: tool.title, description: tool.description + ' 数据来源于同花顺问财。',
      annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: true },
      inputSchema: tool.channel ? { query, size: positive(100).optional() }
        : { query, page: positive(100).optional(), limit: positive(100).optional() },
    }, async args => {
      try { return { content: [{ type: 'text', text: JSON.stringify(await invoke(tool, args, options, signal)) }], isError: false }; }
      catch (error) {
        const failure = error instanceof GatewayError ? error : new GatewayError('upstream_unavailable');
        return { content: [{ type: 'text', text: JSON.stringify({ gateway_error: {
          code: failure.code, retryable: failure.retryable, retry_after: failure.retryAfter,
        } }) }], isError: true };
      }
    });
  }
  return server;
}

export function createApp({ token, apiKey, baseUrl = 'https://openapi.iwencai.com', timeoutMs = 30000 }) {
  if (!token || !Number.isFinite(timeoutMs) || timeoutMs < 1 || timeoutMs > 300000) throw new Error('Invalid MCP server configuration');
  const expected = Buffer.from(`Bearer ${token}`); let active = 0;
  return createServer(async (req, res) => {
    const reply = (status, body) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)); };
    if (req.url === '/healthz' && req.method === 'GET') return reply(200, { service: 'iwencai', credential_configured: Boolean(apiKey), data_coverage: 'unverified' });
    const actual = Buffer.from(req.headers.authorization ?? '');
    if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) return reply(401, { error: 'unauthorized' });
    if (req.headers.origin) return reply(403, { error: 'browser_origin_not_allowed' });
    if (req.url !== '/mcp') return reply(404, { error: 'not_found' });
    if (req.method !== 'POST') return reply(405, { error: 'method_not_allowed' });
    if (!(req.headers['content-type'] ?? '').startsWith('application/json')) return reply(415, { error: 'content_type' });
    if (active >= 32) return reply(429, { error: 'busy' });
    active++;
    const controller = new AbortController();
    res.on('close', () => controller.abort());
    const timer = setTimeout(() => { controller.abort(); if (!res.writableEnded) res.destroy(); }, timeoutMs + 5000);
    let transport, server;
    try {
      let size = 0; const chunks = [];
      for await (const chunk of req) {
        size += chunk.length;
        if (size > 65536) return reply(413, { error: 'request_too_large' });
        chunks.push(chunk);
      }
      let body;
      try { body = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
      catch { return reply(400, { error: 'invalid_json' }); }
      transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
      server = researchServer({ apiKey, baseUrl, timeoutMs }, controller.signal);
      await server.connect(transport);
      await transport.handleRequest(req, res, body);
    } catch {
      if (!res.headersSent) reply(500, { error: 'internal_error' });
      else res.destroy();
    } finally {
      clearTimeout(timer); active--;
      await server?.close();
    }
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  createApp({ token: process.env.FMA_IWENCAI_MCP_TOKEN, apiKey: process.env.IWENCAI_API_KEY,
    baseUrl: process.env.IWENCAI_BASE_URL || undefined,
    timeoutMs: Number(process.env.IWENCAI_TIMEOUT_MS || 30000),
  }).listen(Number(process.env.PORT || 8080), '0.0.0.0');
}
