// Adapted from homeant/iwencai-mcp; pinned provenance and license in UPSTREAM.md.
import { randomBytes } from 'node:crypto';

export class GatewayError extends Error {
  constructor(code, retryable = false, retryAfter = undefined) {
    super(code); this.code = code; this.retryable = retryable; this.retryAfter = retryAfter;
  }
}

export async function invoke(tool, args, options, signal) {
  if (!options.apiKey) throw new GatewayError('source_unconfigured');
  const timeout = AbortSignal.timeout(options.timeoutMs);
  const combined = signal ? AbortSignal.any([signal, timeout]) : timeout;
  const trace = randomBytes(32).toString('hex');
  const search = Boolean(tool.channel);
  const body = search
    ? { query: args.query, channels: [tool.channel], app_id: 'AIME_SKILL', size: args.size ?? '10' }
    : { query: args.query, page: args.page ?? '1', limit: args.limit ?? '10', is_cache: '1', expand_index: 'true' };
  try {
    const response = await fetch(options.baseUrl.replace(/\/$/, '') + (search ? '/v1/comprehensive/search' : '/v1/query2data'), {
      method: 'POST', redirect: 'error', signal: combined,
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${options.apiKey}`,
        'X-Claw-Call-Type': 'normal', 'X-Claw-Skill-Id': tool.skillId, 'X-Claw-Skill-Version': '1.0.0',
        'X-Claw-Plugin-Id': 'none', 'X-Claw-Plugin-Version': 'none', 'X-Claw-Trace-Id': trace },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      await response.body?.cancel();
      const code = ({ 401: 'permission_denied', 403: 'permission_denied', 402: 'quota_exceeded', 429: 'rate_limited' })[response.status] ?? 'upstream_unavailable';
      const retry = response.headers.get('retry-after');
      throw new GatewayError(code, response.status === 429 || response.status >= 500, /^\d{1,6}$/.test(retry ?? '') ? Number(retry) : undefined);
    }
    const reader = response.body.getReader(); let length = 0; const chunks = [];
    try {
      while (true) {
        const { value, done } = await reader.read(); if (done) break;
        length += value.length;
        if (length > 8 * 1024 * 1024) throw new GatewayError('payload_too_large');
        chunks.push(value);
      }
    } finally { await reader.cancel(); }
    let raw;
    try { raw = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch { throw new GatewayError('contract_violation'); }
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new GatewayError('contract_violation');
    const businessCode = raw.code ?? raw.status_code;
    if ([401, 403, '401', '403'].includes(businessCode)) throw new GatewayError('permission_denied');
    if ([402, '402', 'quota_exceeded', 'insufficient_quota'].includes(businessCode)) throw new GatewayError('quota_exceeded');
    if ([429, '429'].includes(businessCode)) throw new GatewayError('rate_limited', true);
    if (raw.success === false || raw.error || ![undefined, null, 0, '0', 200, '200'].includes(businessCode)) {
      throw new GatewayError('upstream_unavailable');
    }
    return { ...raw, trace_id: trace, _http_status: response.status,
      _attribution: '数据来源于同花顺问财 (https://www.iwencai.com/unifiedwap/chat)' };
  } catch (error) {
    if (error instanceof GatewayError) throw error;
    if (combined.aborted) throw new GatewayError(signal?.aborted ? 'cancelled' : 'upstream_timeout', !signal?.aborted);
    throw new GatewayError('upstream_unavailable', true);
  }
}
