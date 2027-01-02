"""Contract tests for the live meter using synthetic counters only."""
from tests import _hermetic, _node  # noqa: F401

import shutil
import unittest
from pathlib import Path

from tokens_cli import report_dashboard


ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "src" / "tokens_cli" / "dashboard_assets" / "meter_core.js"

FIXTURE = r"""
const assert = require('node:assert/strict'), C = UsageMeterCore;
const at = '2026-03-31T16:10:00Z', later = '2026-03-31T16:20:00Z';
const prev = '2026-03-31', day = '2026-04-01', next = '2026-04-02';
const a = [day, 'codex', 'gpt-5.4', [25,12,63,0,0], 2];
const b = [day, 'claude', 'gpt-5.4', [55,15,0,10,0], 2];
const old = [prev, 'claude', 'claude-3', [75,25,0,0,0], 1];
function fixture(rows = [old, a]) {
  const sources = ['claude','codex'];
  const cost = {schema:1, total_incomplete:false, models:[], rows:[],
    components:['cache_read','input','output','cache_write','thoughts']};
  const daily = new Map(), summary = new Map();
  const provenance = {total:0, records:0, sources:{}, skipped:{}};
  for (const [date, source, model, parts, calls, unknown=false] of rows) {
    const total = parts.reduce((n,x)=>n+x,0);
    const id = cost.models.push({source, identity:model, model, hidden:false}) - 1;
    cost.rows.push([date,id,[parts[2],parts[0],parts[1],parts[3],parts[4]],total,calls,unknown]);
    if (!daily.has(date)) {
      daily.set(date,{period:date,total:0,calls:0,models:{},model_calls:{}});
      summary.set(date,{day:date,sources:{}});
    }
    const d=daily.get(date), tools=summary.get(date).sources;
    d.total+=total;
    d.calls+=calls;
    d.models[model]=(d.models[model]||0)+total;
    d.model_calls[model]=(d.model_calls[model]||0)+calls;
    tools[source]=(tools[source]||0)+total;
    const entry=provenance.sources[source] ||= {total:0,records:0};
    entry.total+=total;
    entry.records+=calls;
    provenance.total+=total;
    provenance.records+=calls;
  }
  return {source:sources,source_labels:{claude:'Claude Code',codex:'Codex'},anonymized:false,
    range:{since:null,until:null},snapshot:{snapshot_schema:1,metric_schema:1,timezone:'Asia/Shanghai'},
    day:[...daily.values()],achievement_daily:[...summary.values()],cost,provenance,
    session_series:['never-keep-this'],cwd:'never-keep-this'};
}
const start=C.project(fixture(),at);
"""


def node(body):
    script = CORE.read_text(encoding="utf-8") + "\n" + FIXTURE + "\n" + body
    result = _node.run_node(script, cwd=ROOT, capture_output=True, text=True,
                            encoding="utf-8", check=False)
    if result.returncode:
        raise AssertionError(result.stderr[-2400:])


class MeterAssemblyTests(unittest.TestCase):
    def test_only_live_shell_bundles_meter_assets(self):
        wire = {"v": 1, "s": [], "d": {}}
        live = report_dashboard.render_dashboard(wire, live={"enabled": True})
        for snippet in ["const UsageMeterCore =", "const UsageMeterPanel =", "const UsageReceipt =", "--um-read:#6c70ce"]:
            self.assertEqual(live.count(snippet), 1)
            for offline in (report_dashboard.render_dashboard(wire),
                            report_dashboard.render_dashboard(wire, live={"enabled": True}, demo=True)):
                self.assertNotIn(snippet, offline)
        self.assertLess(live.index("const UsageMeterCore ="), live.index("const UsageMeterPanel ="))
        self.assertLess(live.index("const UsageMeterPanel ="), live.index("function initLiveDashboard()"))


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class MeterCoreTests(unittest.TestCase):
    def test_window_changes_net_to_the_total_without_inventing_missing_splits(self):
        node(r"""
const r = (tool,model,n,read=0)=>({tool,model,tokens:n,calls:1,parts:[n-read,0,read,0,0]});
const current = [r('codex','shared',100,70),r('codex','shared',20,5),r('claude','shared',60,0)];
const prior = [r('codex','shared',100,90),r('gemini','other',80,0)];
const brief = groups=>groups.map(b=>[b.id,b.before,b.after,b.n]);
const tools=C.changes(current,prior,'tool','tokens');
// Equal totals can hide both increases and decreases.
assert.deepEqual(brief(tools),[['gemini',80,null,-80],['claude',null,60,60],['codex',100,120,20]]);
assert.deepEqual(brief(C.changes(current,prior,'model','tokens')),
                 [['shared',100,180,80],['other',80,null,-80]]);
assert.deepEqual(brief(C.changes(current,prior,'tool','cache_read')),
                 [['codex',90,75,-15],['claude',null,0,0],['gemini',0,null,0]]);
for(const metric of ['tokens','nonread','cache_read','calls','input','output','cache_write','thoughts']){
  const total=rows=>rows.reduce((n,r)=>n+C.amount(r,metric),0);
  for(const dimension of ['tool','model']){
    const entries=C.changes(current,prior,dimension,metric);
    assert.equal(entries.reduce((n,e)=>n+e.n,0),total(current)-total(prior));
    for(const e of entries){
      const sub=C.changes(e.rows,e.previous,dimension==='tool'?'model':'tool',metric);
      assert.equal(sub.reduce((n,entry)=>n+entry.n,0),e.n);
    }
  }
}
prior[1].parts=null;
assert.equal(C.changes(current,prior,'tool','nonread'),null);
assert.equal(C.changes(prior,current,'model','cache_read'),null);
assert.deepEqual(C.changes(current,prior,'tool','calls').map(e=>e.n),[1,1,-1]);
assert.equal(C.changes(current,prior,'tool','tokens')[0].n,-80);
""")

    def test_recent_slots_align_empty_periods_and_filter_both_sides(self):
        node(r"""
const data=fixture([old,a,b]); data.snapshot.id='sample';
const envelope={v:1,snapshot:'sample',checked_at:at,end:Date.parse(at)/60000,unplaced:[],rows:[
  [0,day,1,60,1,[15,12,33,0,0]], [1,day,1,40,1,[10,0,30,0,0]],
  [1,day,2,80,2,[55,15,0,10,0]], [4,prev,0,100,1,[75,25,0,0,0]]
]};
const checked=C.project(data,at);
const raw=C.readRecent(envelope,data,at);
const window=C.lookback(raw,15);
assert.equal(window.status,'recent');
assert.equal(window.from,'2026-03-31T23:55:00+08:00');
assert.equal(window.to,'2026-04-01T00:10:00+08:00');
assert.equal(window.prior.to,window.from);
assert.equal(window.tokens,180);
assert.equal(window.rows.length,2);
assert.equal(window.calls,4);
assert.equal(C.amount(window,'nonread'),117);
assert.deepEqual(window.slots.map(s=>s.tokens),[null,120,60]);
assert.deepEqual(window.prior.slots.map(s=>s.tokens),[null,100,null]);
assert.equal(C.lookback(raw,60).tokens,280);
assert.equal(C.lookback(raw,180).slots.length,36);
assert.equal(C.lookback(raw,60).prior.tokens,null);
const picked=C.lookback(raw,15,{tool:'codex',model:'gpt-5.4'});
assert.deepEqual(picked.parts,a[3]);
assert.equal(picked.prior.status,'nomatch');
assert.equal(picked.prior.tokens,null);
assert.equal(C.lookback(raw,60,{tool:'codex',model:'claude-3'}).tokens,null);
const regular=C.focusReport(C.compare(checked),{tool:'claude'});
assert.equal(regular.tokens,80);
assert.equal(regular.historical,null);
assert.equal(C.compare(checked).tokens,180);
assert.throws(()=>C.lookback(raw,90));
""")

    def test_recent_malformed_stale_and_out_of_ledger_values_rejected(self):
        node(r"""
const data=fixture(); data.snapshot.id='first';
const end=Date.parse(at)/60000;
const good={v:1,snapshot:'first',checked_at:at,end,rows:[[0,day,1,75,1,[12,0,63,0,0]]],unplaced:[]};
for (const bad of [
  {snapshot:'other'}, {checked_at:later}, {end:end+1}, {v:2},
  {rows:[...good.rows,...good.rows]}, {rows:[[72,day,1,75,1,null]]},
  {rows:[[0,day,1,75,1,[1,1,1,1,1]]]}, {rows:[[0,day,1,75,1,[75,0,0,0,0]]]},
  {rows:[[0,day,1,75,3,null]]}, {rows:[[0,day,9,1,1,null]]},
  {rows:[[0,prev,0,10,1,null]]}, {rows:[[2,day,1,10,1,null]]},
  {unplaced:[[next,-1]]},
  {rows:[[0,day,1,75,1,null],[1,day,1,40,1,null]]},
  {rows:[[0,day,1,NaN,1,null]]}, {unplaced:[[day,2]]}, {unplaced:[[day,1],[day,1]]}
]) assert.throws(()=>C.readRecent({...good,...bad},data,at));
const incomplete=C.lookback(C.readRecent({...good,unplaced:[[day,1]]},data,at),15);
assert.equal(incomplete.unplaced,1);
assert.equal(incomplete.status,'recent_partial');
assert.equal(incomplete.tokens,75);
const empty=C.lookback(C.readRecent({...good,rows:[]},data,at),15);
assert.equal(empty.tokens,null);
assert.equal(empty.status,'unrecorded');
data.range.since=day;
const short=C.lookback(C.readRecent(good,data,at),15);
assert.equal(short.limited,true);
assert.equal(short.status,'recent_partial');
""")

    def test_one_slot_can_cross_midnight_and_use_both_dates(self):
        node(r"""
const data=fixture(); data.snapshot.id='night';
const when='2026-03-31T16:02:19Z';
const packet={v:1,snapshot:'night',checked_at:when,end:Math.floor(Date.parse(when)/60000),
  rows:[[0,day,1,75,1,[12,0,63,0,0]], [0,prev,0,100,1,[75,25,0,0,0]]],unplaced:[]};
const window=C.lookback(C.readRecent(packet,data,when),15);
assert.equal(window.slots[2].tokens,175);
assert.equal(window.slots[2].calls,2);
assert.equal(window.rows.length,2);
assert.equal(window.from,'2026-03-31T23:47:00+08:00');
assert.equal(window.to,'2026-04-01T00:02:00+08:00');
""")

    def test_recent_hours_use_elapsed_time_across_offset_change(self):
        node(r"""
const when='2026-11-01T06:40:00Z',d='2026-11-01';
const data=fixture([[d,'codex','gpt-5.4',[10,0,0,0,0],2]]);
data.snapshot={...data.snapshot,id:'new',timezone:'America/New_York'};
const p={v:1,snapshot:'new',checked_at:when,end:Date.parse(when)/60000,unplaced:[],
         rows:[[1,d,0,6,1,null],[13,d,0,4,1,null]]};
const window=C.lookback(C.readRecent(p,data,when),60);
assert.equal(window.from,'2026-11-01T01:40:00-04:00');
assert.equal(window.to,'2026-11-01T01:40:00-05:00');
assert.equal(window.tokens,6);
assert.equal(window.prior.tokens,4);
assert.equal(window.parts,null);
""")

    def test_private_v1_checkpoint_matches_compact_format(self):
        node(r"""
assert.deepEqual(start, {
  v:1,at:'2026-04-01T00:10:00+08:00',
  scope:{sources:['claude','codex'],timezone:'Asia/Shanghai',since:null,until:null,anonymized:false},
  tokens:200,calls:3,rows:[[prev,null,null,100,1,null],[day,'codex','gpt-5.4',100,2,[25,12,63,0,0]]]
});
assert.deepEqual(C.validate(JSON.parse(JSON.stringify(start)),start.scope),start);
assert.deepEqual(C.compact(start),start);
assert(!JSON.stringify(start).includes('never-keep-this'));
const custom=C.project(fixture([[day,'claude','/private/never-keep-this',[10,0,0,0,0],1]]),at);
assert.equal(custom.rows[0][2],'other');
assert(!JSON.stringify(custom).includes('never-keep-this'));
""")

    def test_grouped_model_and_tool_ledger_is_independent_of_catalog_order(self):
        node(r"""
const more=[day,'codex','gpt-5.4',[1,2,50,0,2],1];
const point=C.project(fixture([more,b,old,a]),later);
const result=C.compare(point,start);
assert.equal(result.status,'changed');
assert.equal(result.tokens,135);
assert.equal(result.calls,3);
assert.deepEqual(result.parts,[56,17,50,10,2]);
assert.equal(C.amount(result,'nonread'),85);
assert.equal(C.rank(result.rows,'model','nonread')[0].n,85);
assert.deepEqual(C.rank(result.rows,'tool','cache_read').map(x=>x.n),[50,0]);
assert.equal(C.compare(point).tokens,235);
assert.equal(C.compare(point).calls,5);
""")

    def test_rollover_separates_older_corrections_and_validates_finished_record(self):
        node(r"""
const late=[prev,'claude','claude-3',[90,30,0,0,0],2];
const newer=[next,'codex','gpt-5.4',[2,3,100,0,0],1];
const end=C.project(fixture([a,b,late,newer]),'2026-04-01T16:01:00Z',day);
assert.deepEqual(C.validate(end,start.scope,day),end);
const r=C.compare(end,start);
assert.deepEqual(r.historical,{days:1,tokens:20,calls:1});
assert.equal(r.tokens,185);
assert.equal(r.calls,3);
assert.equal(r.tokens+r.historical.tokens,end.tokens-start.tokens);
assert.equal(C.rank(r.rows,'day','tokens')[0].id,next);
assert.equal(C.compare(end).tokens,105);
const again=C.compact(end);
assert.equal(again.rows.find(row=>row[0]===day)[1],null);
assert.throws(()=>C.compare(again,start));
assert.equal(C.compare(C.project(fixture([a]),later),start).historical.tokens,-100);
""")

    def test_waiting_absent_unchanged_and_revised_are_distinct(self):
        node(r"""
assert.equal(C.compare(start,start).status,'waiting');
assert.equal(C.compare(start,start).tokens,null);
const precision = fraction=>C.project(fixture(),at.replace('Z',fraction+'Z'));
assert.equal(C.compare(precision('.000000'),start).status,'waiting');
assert.equal(C.compare(precision('.000002'),precision('.000001')).status,'unchanged');
assert.throws(()=>C.compare(precision('.000001'),precision('.000002')),/older/);
const absent=C.compare(C.project(fixture([old]),at));
assert.equal(absent.status,'unrecorded');
assert.equal(absent.tokens,null);
const unchanged=C.compare(C.project(fixture([old,a]),later),start);
assert.equal(unchanged.status,'unchanged');
assert.equal(unchanged.tokens,0);
assert.throws(()=>C.compare(C.project(fixture([old,a,b]),at),start),/conflict/);
assert.throws(()=>C.compare(start,C.project(fixture(),later)),/older/);
for(const parts of [[50,30,20,0,0],[120,60,0,0,0]]){
  const r=C.compare(C.project(fixture([old,[day,'codex','gpt-5.4',parts,3]]),later),start);
  assert.equal(r.status,'revised');
  assert.equal(r.parts,null);
}
const corrected=C.compare(C.project(fixture([b]),later),start);
assert.equal(corrected.tokens,-20);
assert.equal(corrected.status,'revised');
""")

    def test_missing_parts_never_turn_into_zeros(self):
        node(r"""
const partial=C.project(fixture([a,[...b,true]]),later);
const r=C.compare(partial);
assert.equal(r.tokens,180);
assert.equal(r.parts,null);
assert.deepEqual(C.rank(r.rows,'tool','nonread').map(x=>x.n),[37,null]);
assert.equal(C.rank(r.rows,'model','nonread')[0].n,null);
const input=fixture([a,b]);
input.cost.rows[0][2][1]++;
assert.equal(C.compare(C.project(input,at)).parts,null);
const hidden=fixture([a]);
hidden.cost.models[0].hidden=true;
assert.equal(C.project(hidden,at).rows[0][2],'other');
assert.equal(C.project(hidden,at).rows[0][5],null);
""")

    def test_bad_inputs_fail_closed_even_with_valid_grand_total(self):
        node(r"""
for (const change of [
  d=>d.provenance.skipped={codex:1}, d=>d.provenance.sources.codex.records++,
  d=>d.source=['claude'],d=>d.snapshot.metric_schema=0,d=>d.cost.total_incomplete=true,
  d=>d.day[1].model_calls['gpt-5.4']++,d=>d.day[1].models['gpt-5.4']--,
  d=>d.achievement_daily[1].sources={claude:100},d=>d.cost.rows[1][4]=-1,
  d=>d.cost.rows[0][3]=Number.MAX_SAFE_INTEGER+1,d=>d.day[1].period='2026-02-30',
  d=>d.cost.models[0].identity='other',d=>d.cost.models[0].source='codex',
  d=>d.day.push(d.day[1]),d=>d.anonymized=true]) {
  const input=fixture(); change(input); assert.throws(()=>C.project(input,at));
}
assert.throws(()=>C.project(fixture(),'2026-04-01T12:00:00'));
""")

    def test_untrusted_start_scope_and_duplicate_rows(self):
        node(r"""
for(const mutate of [s=>s.v=true,s=>s.at='2026-03-31T16:10:00+00:00',s=>s.calls++,
  s=>s.scope.sources.reverse(),s=>s.scope.until=day,s=>s.scope.timezone='UTC',
  s=>s.rows[1][2]='=UNTRUSTED()',s=>s.rows[1][5][0]--,s=>s.rows[0][2]='secret',
  s=>s.rows[1][1]='not-a-tool',s=>s.rows[1][3]='100',s=>s.extra='bad',
  s=>{s.rows.push(s.rows[0]);s.tokens+=100;s.calls++}]) {
  const candidate=structuredClone(start); mutate(candidate);
  assert.throws(()=>C.validate(candidate,start.scope));
}
""")

    def test_daylight_saving_repeated_clock_hour_has_two_valid_instants(self):
        node(r"""
const data=fixture();
data.snapshot.timezone='America/New_York';
const before=C.project(data,'2026-11-01T05:15:00Z');
const after=C.project(data,'2026-11-01T06:15:00Z');
assert.equal(before.at,'2026-11-01T01:15:00-04:00');
assert.equal(after.at,'2026-11-01T01:15:00-05:00');
assert.equal(C.compare(after,before).status,'unchanged');
assert.throws(()=>C.compare(before,after),/older/);
""")
