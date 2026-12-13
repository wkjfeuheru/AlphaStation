// Bounded scheduling only: authorization, request identity and metering stay in call().
export const MAX_INFLIGHT = 10;

// One scheduler per program, shared by all symbols and all nested reads.
export function createResearch(call, metadata = {}, limit = MAX_INFLIGHT) {
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_INFLIGHT) throw new Error('invalid_concurrency');
  const queue = [];
  let active = 0, serial = 0;
  function pump() {
    while (queue.length && active < limit) {
      const job = queue.shift();
      active++;
      Promise.resolve().then(() => call(job.name, job.args, 'research.' + (++serial)))
        .then(job.resolve, job.reject).finally(() => { active--; pump(); });
    }
  }
  function invoke(name, args) {
    return new Promise((resolve, reject) => { queue.push({name,args,resolve,reject}); pump(); });
  }
  function calculate(operation, values) {
    const request = invoke('calculate', {operation, values});
    // A Promise normally returns undefined for .value, losing the cause at serialization.
    if (operation === 'median' || operation === 'ratio') {
      Object.defineProperty(request, 'value', {get() {
        request.catch(() => {});
        throw new TypeError('unawaited_calculation');
      }});
    }
    return request;
  }
  function checkRow(row) {
    if (row?.metrics instanceof Promise) throw new TypeError('unawaited_calculation');
    if (typeof row?.symbol !== 'string' || !row.metrics || typeof row.metrics !== 'object' ||
        Array.isArray(row.metrics)) throw new TypeError('invalid_research_row');
    if (typeof row.metrics.symbol === 'string' && row.metrics.metrics != null)
      throw new TypeError('nested_metrics');
  }
  function stock(symbol) {
    const refs = new Set();
    async function read(dataset, fields) {
      if (Array.isArray(dataset)) {
        const entries = await Promise.all(dataset.map(async key => [key, await read(key)]));
        return Object.fromEntries(entries);
      }
      const args = {symbol, dataset};
      if (fields !== undefined) args.fields = fields;
      const response = await invoke('snapshot_read', args);
      for (const ref of response.source_refs) refs.add(ref);
      return response.data;
    }
    function metrics(values, missing = []) {
      return {symbol, ...(metadata.period != null ? {period: metadata.period} : {}),
              metrics: values, missing, source_refs: [...refs].sort()};
    }
    return Object.freeze({symbol, read, calculate, metrics});
  }
  function rank(rows, key, direction = 'asc') {
    if (typeof key === 'string' && key.includes(':')) [key,direction] = key.split(':');
    if (!['asc','desc'].includes(direction)) throw new Error('invalid_rank_direction');
    const get = typeof key === 'function' ? key : row => row.metrics[key];
    return rows.map(row => {
      checkRow(row);
      const value = get(row);
      if (value instanceof Promise) throw new TypeError('unawaited_calculation');
      if (value !== null && !Number.isFinite(value)) throw new Error('invalid_rank_metric');
      return {symbol:row.symbol, value};
    }).sort((a,b) => {
      if ((a.value == null) !== (b.value == null)) return a.value == null ? 1 : -1;
      return (a.value-b.value)*(direction === 'asc' ? 1 : -1) || a.symbol.localeCompare(b.symbol);
    }).map(row => row.symbol);
  }
  const select = (rows, predicate) => rows.filter(predicate).map(r=>r.symbol).sort();
  return Object.freeze({
    map: (symbols, mapper) => mapLimit(symbols, (s,i) => mapper(stock(s),i), limit),
    rank, select, calculate,
    result(rows, options = {}) {
      if (!Array.isArray(rows)) throw new TypeError('invalid_research_row');
      rows.forEach(checkRow);
      if (new Set(rows.map(r=>r.symbol)).size !== rows.length) throw new Error('duplicate_symbol');
      const ranking = options.ranking ?? (options.rank ? rank(rows, options.rank) : []);
      const selected = options.selected ?? (options.select ? select(rows, options.select) : []);
      return result({task_id: metadata.task_id ?? options.task_id,
        rows: [...rows].sort((a,b)=>a.symbol.localeCompare(b.symbol)),
        ranking, selected: [...selected].sort(), summary: options.summary ?? {}});
    }
  });
}

export function result(value) {
  const summary = JSON.stringify(value, (_key, item) => {
    if (item instanceof Promise) throw new TypeError('unawaited_calculation');
    if (typeof item === 'number' && !Number.isFinite(item)) throw new TypeError('invalid_result_number');
    if (typeof item === 'undefined' || typeof item === 'function' || typeof item === 'symbol')
      throw new TypeError('invalid_result_value');
    return item;
  });
  return {summary, missing: []};
}

export async function mapLimit(items, mapper, concurrency = MAX_INFLIGHT) {
  if (!Array.isArray(items) || typeof mapper !== 'function') throw new TypeError('invalid_map_arguments');
  if (!Number.isInteger(concurrency) || concurrency < 1 || concurrency > MAX_INFLIGHT) throw new Error('invalid_concurrency');
  const result = new Array(items.length);
  let cursor = 0, failed = false, failure;
  async function worker() {
    while (!failed && cursor < items.length) {
      const index = cursor++;
      try { result[index] = await mapper(items[index], index); }
      catch (error) { if (!failed) { failed = true; failure = error; } }
    }
  }
  // Drain already dispatched requests before propagating failure.
  await Promise.all(Array.from({length: Math.min(concurrency, items.length)}, worker));
  if (failed) throw failure;
  return result;
}

export function safeError(error) {
  const kind = ['Error','ReferenceError','TypeError','SyntaxError','RangeError'].includes(error?.name) ? error.name : 'Error';
  const codes = ['invalid_argument','permission_denied','tool_concurrency','request_id_required',
    'duplicate_inflight_request','sandbox_disconnected','invalid_concurrency','tool_failed',
    'nested_metrics','invalid_research_row','invalid_rank_metric','unawaited_calculation','invalid_rank_direction',
    'stock_required','invalid_data_access'];
  let rawCode = String(error?.code ?? error?.message ?? '').toLowerCase();
  if (kind === 'TypeError' && /\.(read|metrics|calculate|symbol) is not a function$/.test(rawCode))
    rawCode = 'stock_required';
  if (kind === 'TypeError' && rawCode === "cannot read properties of undefined (reading 'map')")
    rawCode = 'invalid_data_access';
  const line = String(error?.stack ?? '').match(/(?:file:\/\/)?\/input\/program\.mjs:(\d+)/);
  const id = value => typeof value === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}$/.test(value) ? value : null;
  return {kind, code: codes.includes(rawCode) ? rawCode : 'program_exception',
    line: line ? Number(line[1]) : null, tool: id(error?.tool), request_id: id(error?.request_id)};
}
