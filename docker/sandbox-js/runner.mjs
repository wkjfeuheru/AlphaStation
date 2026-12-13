import {createConnection} from 'node:net';
import {open, readFile} from 'node:fs/promises';
import {constants} from 'node:fs';
import {createResearch, mapLimit, result, safeError, MAX_INFLIGHT} from './sdk.mjs';

const limits = {frame: 12 * 1024 * 1024, output: 6 * 1024 * 1024};
const config = JSON.parse(await readFile('/input/control.json', 'utf8'));
const socket = createConnection('/channel/runner.sock');
const pending = new Map();
let sequence = 0;
let buffered = Buffer.alloc(0);

function send(frame) {
  const body = Buffer.from(JSON.stringify(frame));
  if (body.length > limits.frame) throw new Error('frame_too_large');
  const prefix = Buffer.alloc(4);
  prefix.writeUInt32BE(body.length);
  socket.write(Buffer.concat([prefix, body]));
}

socket.on('data', (chunk) => {
  buffered = Buffer.concat([buffered, chunk]);
  while (buffered.length >= 4) {
    const length = buffered.readUInt32BE();
    if (length > limits.frame) {
      socket.destroy(new Error('frame_too_large'));
      return;
    }
    if (buffered.length < length + 4) return;
    const envelope = JSON.parse(buffered.subarray(4, length + 4));
    buffered = buffered.subarray(length + 4);
    const done = pending.get(envelope.request_id);
    pending.delete(envelope.request_id);
    if (!done) continue;
    if (envelope.status === 'ok') done.resolve(envelope.result);
    else done.reject(Object.assign(new Error(envelope.error ?? 'tool_failed'),
      {code: envelope.error, tool: done.tool, request_id: envelope.request_id}));
  }
});

function disconnected() {
  for (const done of pending.values()) done.reject(new Error('sandbox_disconnected'));
  pending.clear();
}
socket.on('error', disconnected);
socket.on('close', disconnected);

async function call(tool, args, requestId) {
  if (!Object.hasOwn(config.contracts, tool)) throw new Error('permission_denied');
  if (pending.size >= MAX_INFLIGHT) throw new Error('tool_concurrency');
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}$/.test(requestId ?? '')) throw new Error('request_id_required');
  if (pending.has(requestId)) throw new Error('duplicate_inflight_request');
  if (socket.destroyed) throw new Error('sandbox_disconnected');
  return new Promise((resolve, reject) => {
    pending.set(requestId, {resolve, reject, tool});
    try {
      send({type: 'call', protocol_version: 1, stage_id: config.id, request_id: requestId,
        call_seq: ++sequence, tool_ref: tool, schema_version: config.contracts[tool], arguments: args});
    } catch (error) {
      pending.delete(requestId);
      reject(error);
    }
  });
}

async function collect() {
  let remaining = limits.output;
  const files = {};
  for (const name of config.outputs) {
    let fd;
    try {
      fd = await open('/output/' + name, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
      const stat = await fd.stat();
      if (!stat.isFile() || stat.nlink !== 1 || stat.size > remaining) throw new Error('invalid_output_file');
      const bytes = await fd.readFile();
      if (bytes.length > remaining) throw new Error('outputs_too_large');
      remaining -= bytes.length;
      files[name] = bytes.toString('base64');
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    } finally {
      await fd?.close();
    }
  }
  return files;
}

try {
  const program = (await import('file:///input/program.mjs')).default;
  const input = JSON.parse(await readFile('/input/inputs.json', 'utf8'));
  const frozen = JSON.parse(await readFile('/input/materials.json', 'utf8'));
  const aliases = Object.create(null);
  for (const name of Object.keys(config.contracts)) {
    const alias = name.replace(/[^a-zA-Z0-9_-]/g, '_');
    if (Object.hasOwn(aliases, alias) || ['call', 'mapLimit', 'result'].includes(alias)) throw new Error('duplicate_tool_alias');
    aliases[alias] = name;
  }
  const tools = Object.freeze(Object.assign(Object.create(null), {call, mapLimit, result},
    Object.fromEntries(Object.entries(aliases).map(([alias, name]) =>
      [alias, (args, requestId) => call(name, args, requestId ?? `auto.${sequence + 1}`)]))));
  const research = createResearch(call, input, config.in_flight ?? MAX_INFLIGHT);
  const outputResult = await program({input, materials: frozen, tools, research, output: '/output'});
  send({type: 'result', stage_id: config.id, result: outputResult, files: await collect()});
} catch (error) {
  send({type: 'failure', stage_id: config.id, diagnostic: safeError(error)});
  process.exitCode = 1;
} finally {
  socket.end();
}
