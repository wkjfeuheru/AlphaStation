"""Run the real JS helper, including rejection/drain behavior."""
from pathlib import Path
import subprocess


def test_research_errors_are_actionable_without_echoing_exception_values():
    from finance_multiagent.harness.ports.sandbox import ProgramDiagnostic
    import json
    module = (Path(__file__).resolve().parents[3] / 'docker/sandbox-js/sdk.mjs').as_uri()
    code = """
import {createResearch, safeError} from 'SDK';
const api=createResearch(async()=>({value:3}),{task_id:'test'});
const rows=await api.map(['A'],s=>s.metrics({x:1}));
const diagnostics=[];
for(const attempt of [
  ()=>api.result([{symbol:'A',metrics:rows[0]}]),
  ()=>api.rank(rows,'unknown'),
  ()=>api.calculate('median',[1]).value,
  ()=>api.result(rows,{summary:{x:Promise.resolve(3)}}),
  ()=>{const s='private_value';s.read('prices')},
  ()=>{const d=[];d.data.map(x=>x)},
  ()=>{throw new TypeError('secret value')}
]) {
  try {attempt()} catch(error){ diagnostics.push(safeError(error)); }
}
console.log(JSON.stringify(diagnostics));
""".replace('SDK',module)
    raw = subprocess.check_output(['node','--input-type=module','-e',code], text=True)
    assert 'private_value' not in raw and 'secret' not in raw
    assert [ProgramDiagnostic.model_validate(d).code for d in json.loads(raw)] == [
        'nested_metrics','invalid_rank_metric','unawaited_calculation','unawaited_calculation',
        'stock_required','invalid_data_access','program_exception']


def test_map_limit_bounds_concurrency_preserves_order_and_drains_failure():
    root = Path(__file__).resolve().parents[3]
    module = (root / 'docker/sandbox-js/sdk.mjs').as_uri()
    code = f"""
import assert from 'node:assert/strict';
import {{mapLimit}} from '{module}';
let active=0, peak=0;
const items=Array.from({{length:23}},(_,i)=>i);
const result=await mapLimit(items,async (x)=>{{
 active++; peak=Math.max(peak,active);
 await new Promise(r=>setTimeout(r,5)); active--; return x*2;
}});
assert.equal(peak,10); assert.deepEqual(result,items.map(x=>x*2));
let starts=0;
await assert.rejects(mapLimit(items,async x=>{{
 starts++; active++; await new Promise(r=>setTimeout(r,x===0?1:10)); active--;
 if(x===0)throw new Error('fail');
}}),/fail/);
assert.equal(active,0); assert.equal(starts,10);
assert.deepEqual(await mapLimit([],async x=>x),[]);
for(const invalid of [0,11,1.5]) await assert.rejects(mapLimit([1],async x=>x,invalid),/concurrency/);
active=0; peak=0;
await mapLimit(items,async()=>{{active++;peak=Math.max(peak,active);await new Promise(r=>setTimeout(r,2));active--;}},3);
assert.equal(peak,3);
"""
    result = subprocess.run(['node', '--input-type=module', '-e', code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_safe_error_drops_messages_and_host_paths():
    root = Path(__file__).resolve().parents[3]
    module = (root / 'docker/sandbox-js/sdk.mjs').as_uri()
    code = f"""
import assert from 'node:assert/strict';
import {{safeError}} from '{module}';
const error = new ReferenceError('secret-value');
error.stack = 'secret-value\\n at f (file:///input/program.mjs:12:8)\\n at /host/private.js:9:1';
const value=safeError(error);
assert.equal(value.kind,'ReferenceError'); assert.equal(value.line,12);
assert(!JSON.stringify(value).includes('secret')); assert(!JSON.stringify(value).includes('/host'));
"""
    result = subprocess.run(['node', '--input-type=module', '-e', code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_sdk_builds_envelope_without_losing_business_fields():
    module = (Path(__file__).resolve().parents[3] / 'docker/sandbox-js/sdk.mjs').as_uri()
    code = f"""
import assert from 'node:assert/strict';
import {{result}} from '{module}';
const value={{rows:[{{symbol:'A',value:7}}],source_refs:['evidence']}};
assert.deepEqual(result(value),{{summary:JSON.stringify(value),missing:[]}});
assert.throws(()=>result(undefined));
assert.throws(()=>result({{value:NaN}}));
assert.throws(()=>result({{value:Infinity}}));
"""
    outcome = subprocess.run(['node', '--input-type=module', '-e', code], capture_output=True, text=True)
    assert outcome.returncode == 0, outcome.stderr


def test_research_contract_parallel_reads_evidence_and_deterministic_order():
    module = (Path(__file__).resolve().parents[3] / 'docker/sandbox-js/sdk.mjs').as_uri()
    code = """
import assert from 'node:assert/strict';
import {createResearch} from 'SDK';
let active=0, peak=0;
const ids=new Set();
const api=createResearch(async (name,args,id)=>{
  assert(!ids.has(id)); ids.add(id); peak=Math.max(peak,++active);
  await new Promise(resolve=>setTimeout(resolve,2)); active--;
  if(name==='snapshot_read')return {data:2,source_refs:[args.symbol+args.dataset]};
  assert.equal(name,'calculate'); return {value:args.values[0]/args.values[1]};
},{task_id:'sample',period:'2025'});
const symbols=Array.from({length:15},(_,i)=>String(99-i));
const rows=await api.map(symbols,async stock=>{
  const {a,b}=await stock.read(['a','b']);
  return stock.metrics({pe:(await stock.calculate('ratio',[a,b])).value});
});
assert.equal(peak,10); assert.equal(ids.size,45);
assert.deepEqual(rows.map(r=>r.symbol),symbols);
assert.deepEqual(rows[0].source_refs,['99a','99b']);
rows[14].metrics.pe=null;
const answer=JSON.parse(api.result(rows,{rank:'pe:desc',select:r=>r.symbol==='98'}).summary);
assert.equal(answer.task_id,'sample'); assert.equal(answer.rows[0].period,'2025');
assert.equal(answer.rows[0].symbol,'85'); assert.equal(answer.ranking.at(-1),'85');
assert.equal(answer.ranking[0],'86'); assert.deepEqual(answer.selected,['98']);
assert.deepEqual(api.rank(rows,r=>r.metrics.pe,'asc'),answer.ranking);
assert.throws(()=>api.result([...rows,rows[0]]));
""".replace('SDK', module)
    result = subprocess.run(['node','--input-type=module','-e',code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
