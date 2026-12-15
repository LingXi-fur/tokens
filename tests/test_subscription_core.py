"""Synthetic contracts for the subscription value payback core."""
from tests import _hermetic  # noqa: F401
from tests import _node
import re
import shutil
import unittest
from pathlib import Path

from tests.test_dashboard_range import _extract_function

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src/tokens_cli/dashboard_assets"
HAVE_NODE = shutil.which("node") is not None


def harness():
    source = (ASSETS / "dashboard.js").read_text(encoding="utf-8")
    iso_re = re.search(r"^const ISO_DAY_RE=.*?;", source, re.M).group(0)
    helpers = "\n".join(_extract_function(source, name)
                        for name in ("isoDayValid", "addISODays"))
    assets = "\n;\n".join((ASSETS / name).read_text(encoding="utf-8")
                          for name in ("cost_core.js", "subscription_core.js"))
    return iso_re + "\n" + helpers + "\n" + assets + r"""
const subCore=SubscriptionCore.create({CostCore,isoDayValid,addISODays});
const assert=require('node:assert/strict');
const S=1000000000000n;
const mkModel=(source,model,identity=model,hidden=false)=>({source,model,identity,hidden});
const mkRow=(day,idx,inp,out=0,cr=0,cw=0,th=0,uncertain=false)=>[day,idx,[inp,out,cr,cw,th],inp+out+cr+cw+th,1,uncertain];
const mkCost=(models,rows,extra={})=>({schema:1,components:CostCore.parts.slice(),models,rows,...extra});
const mkSub=(overrides={})=>({
  id:'sub-1',
  name:'Claude Max',
  monthlyFee:'200.00',
  billingDay:1,
  sources:['claude'],
  prefixes:[],
  startDate:'2026-01-01',
  endDate:'',
  ...overrides
});
"""


def run_node(body):
    result = _node.run_node(harness() + body, cwd=ROOT,
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise AssertionError(result.stderr[-4000:])


class SubscriptionAssetTests(unittest.TestCase):
    def test_subscription_core_exists(self):
        self.assertTrue((ASSETS / "subscription_core.js").is_file())


@unittest.skipUnless(HAVE_NODE, "Node.js is required")
class SubscriptionCoreTests(unittest.TestCase):
    def test_billing_cycle_boundaries_day_1_and_28_cross_month_and_cross_year(self):
        run_node(r"""
// Billing day 1: full calendar month
assert.deepEqual(subCore.billingCycleFor('2026-12-01',1),{
  cycleStart:'2026-12-01',cycleEnd:'2026-12-31',nextCycleStart:'2027-01-01'
});
assert.deepEqual(subCore.billingCycleFor('2026-12-31',1),{
  cycleStart:'2026-12-01',cycleEnd:'2026-12-31',nextCycleStart:'2027-01-01'
});
// Non-leap Feb vs leap Feb for billing day 1
assert.deepEqual(subCore.billingCycleFor('2026-02-15',1),{
  cycleStart:'2026-02-01',cycleEnd:'2026-02-28',nextCycleStart:'2026-03-01'
});
assert.deepEqual(subCore.billingCycleFor('2028-02-15',1),{
  cycleStart:'2028-02-01',cycleEnd:'2028-02-29',nextCycleStart:'2028-03-01'
});

// Billing day 28: cross-year (Dec 28 -> Jan 27)
assert.deepEqual(subCore.billingCycleFor('2026-12-28',28),{
  cycleStart:'2026-12-28',cycleEnd:'2027-01-27',nextCycleStart:'2027-01-28'
});
assert.deepEqual(subCore.billingCycleFor('2027-01-10',28),{
  cycleStart:'2026-12-28',cycleEnd:'2027-01-27',nextCycleStart:'2027-01-28'
});
assert.deepEqual(subCore.billingCycleFor('2027-01-27',28),{
  cycleStart:'2026-12-28',cycleEnd:'2027-01-27',nextCycleStart:'2027-01-28'
});
// Billing day 28: cross-month Feb -> Mar (non-leap 28d vs leap 29d)
assert.deepEqual(subCore.billingCycleFor('2026-02-28',28),{
  cycleStart:'2026-02-28',cycleEnd:'2026-03-27',nextCycleStart:'2026-03-28'
});
assert.deepEqual(subCore.billingCycleFor('2026-03-10',28),{
  cycleStart:'2026-02-28',cycleEnd:'2026-03-27',nextCycleStart:'2026-03-28'
});
assert.deepEqual(subCore.billingCycleFor('2028-03-10',28),{
  cycleStart:'2028-02-28',cycleEnd:'2028-03-27',nextCycleStart:'2028-03-28'
});
// Day before billing day 28 stays in previous cycle
assert.deepEqual(subCore.billingCycleFor('2026-02-27',28),{
  cycleStart:'2026-01-28',cycleEnd:'2026-02-27',nextCycleStart:'2026-02-28'
});

// Only rows inside [windowStart, today] count across year boundary
const m0=mkModel('claude','claude-opus-5.5','claude-opus-5.5');
// Official claude-opus-5.5 input rate = $4/M
const rows=[
  mkRow('2026-12-27',0,10000000), // previous cycle ($40) -> excluded
  mkRow('2026-12-28',0,25000000), // cycle start ($100) -> included
  mkRow('2027-01-05',0,15000000), // in cycle ($60) -> included
  mkRow('2027-01-11',0,10000000), // after today ($40) -> excluded
];
const res=subCore.compute({
  subscription:mkSub({billingDay:28,monthlyFee:'200.00',startDate:'2026-06-01'}),
  today:'2027-01-10',
  cost:mkCost([m0],rows)
});
assert.equal(res.ok,true);
assert.equal(res.cycleStart,'2026-12-28');
assert.equal(res.cycleEnd,'2027-01-27');
assert.equal(res.elapsedDays,14); // Dec 28..31 (4) + Jan 1..10 (10)
assert.equal(res.daysLeft,17);    // Jan 11..27 (17)
assert.equal(res.cycleDays,31);
assert.equal(res.equivalent,160n*S); // $100 + $60
assert.equal(res.paidBack,false);
assert.equal(subCore.multipleText(res.multiple.num,res.multiple.den),'0.8×');

// Start date mid-cycle clips windowStart; prior usage does not count
const clipped=subCore.compute({
  subscription:mkSub({billingDay:1,monthlyFee:'100.00',startDate:'2026-12-10'}),
  today:'2026-12-19',
  cost:mkCost([m0],[
    mkRow('2026-12-05',0,25000000), // before startDate -> excluded
    mkRow('2026-12-10',0,25000000), // on startDate -> $100
  ])
});
assert.equal(clipped.windowStart,'2026-12-10');
assert.equal(clipped.elapsedDays,10);
assert.equal(clipped.daysLeft,12);
assert.equal(clipped.cycleDays,22);
assert.equal(clipped.equivalent,100n*S);
assert.equal(clipped.paidBack,true);
""")

    def test_source_and_model_prefix_scoping_including_other_identity(self):
        run_node(r"""
const opus=mkModel('claude','claude-opus-5.5','other');
const sonnet=mkModel('claude','CLAUDE-SONNET-5.5','other');
const haiku=mkModel('claude','claude-haiku-5.5','other');
const ocOpus=mkModel('opencode','claude-opus-5.5','other');
const models=[opus,sonnet,haiku,ocOpus];
const prices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(opus)]:{rates:['4','0','0','0','0'],note:''},
  [CostCore.modelKey(sonnet)]:{rates:['2','0','0','0','0'],note:''},
  [CostCore.modelKey(haiku)]:{rates:['1','0','0','0','0'],note:''},
  [CostCore.modelKey(ocOpus)]:{rates:['10','0','0','0','0'],note:''}
}};
const rows=[
  mkRow('2026-12-10',0,1000000), // claude opus -> $4
  mkRow('2026-12-10',1,1000000), // claude SONNET -> $2
  mkRow('2026-12-10',2,1000000), // claude haiku -> $1
  mkRow('2026-12-10',3,1000000), // opencode opus -> $10
];
const cost=mkCost(models,rows);

// claude + prefixes ['claude-opus-', 'claude-sonnet-'] (case-insensitive) => $4 + $2 = $6
const r1=subCore.compute({
  subscription:mkSub({sources:['claude'],prefixes:['claude-opus-','claude-sonnet-'],monthlyFee:'10.00'}),
  today:'2026-12-15',cost,config:prices
});
assert.equal(r1.equivalent,6n*S);

// Multi-source ['claude','opencode'] + prefix ['claude-opus-'] => $4 + $10 = $14
const r2=subCore.compute({
  subscription:mkSub({sources:['claude','opencode'],prefixes:['claude-opus-'],monthlyFee:'10.00'}),
  today:'2026-12-15',cost,config:prices
});
assert.equal(r2.equivalent,14n*S);

// Empty prefixes covers all models of selected source => $4 + $2 + $1 = $7
const r3=subCore.compute({
  subscription:mkSub({sources:['claude'],prefixes:[],monthlyFee:'10.00'}),
  today:'2026-12-15',cost,config:prices
});
assert.equal(r3.equivalent,7n*S);
""")

    def test_unpriced_tokens_are_excluded_from_value_and_counted(self):
        run_node(r"""
const priced=mkModel('claude','claude-opus-5.5','claude-opus-5.5'); // official $4/M input
const unpriced=mkModel('claude','claude-mystery-preview','claude-mystery-preview');
const hidden=mkModel('claude','claude-hidden','claude-hidden',true);
const cost=mkCost([priced,unpriced,hidden],[
  mkRow('2026-12-05',0,5000000),             // $20 priced
  mkRow('2026-12-05',1,2000000,500000),      // 2.5M unpriced (no official rate)
  mkRow('2026-12-05',2,300000),              // 300K hidden (unpriced)
  mkRow('2026-12-05',0,100000,0,0,0,0,true), // 100K uncertain (unpriced)
]);
const res=subCore.compute({
  subscription:mkSub({monthlyFee:'20.00',billingDay:1,startDate:'2026-12-01'}),
  today:'2026-12-10',
  cost
});
assert.equal(res.equivalent,20n*S);
assert.equal(res.unpricedTokens,2900000n); // 2,500,000 + 300,000 + 100,000
assert.equal(res.paidBack,true);
""")

    def test_multiple_daily_average_extrapolation_and_status_edges(self):
        run_node(r"""
const m0=mkModel('claude','claude-opus-5.5','claude-opus-5.5'); // $4/M input
// Dec 1..31 (31d cycle). Today Dec 19 -> 19 elapsed, 12 left.
// 160M input tokens * $4/M = $640 equivalent on $200/mo -> 3.2x!
const res=subCore.compute({
  subscription:mkSub({monthlyFee:'200.00',billingDay:1,startDate:'2026-12-01'}),
  today:'2026-12-19',
  cost:mkCost([m0],[mkRow('2026-12-10',0,160000000)])
});
assert.equal(res.equivalent,640n*S);
assert.equal(res.paidBack,true);
assert.equal(res.elapsedDays,19);
assert.equal(res.daysLeft,12);
assert.equal(res.multipleTenths,32n);
assert.equal(subCore.multipleText(res.multiple.num,res.multiple.den),'3.2×');
// Daily avg: $640 / 19 = $33.6842... -> $33.68
assert.equal(subCore.rationalMoneyText(res.dailyAvg.num,res.dailyAvg.den),'$33.68');
// Projected: $640 * 31 / 19 = $1044.21; projected multiple = 19840 / 3800 = 5.221... -> 5.2x
assert.equal(subCore.rationalMoneyText(res.projectedEquivalent.num,res.projectedEquivalent.den),'$1,044.21');
assert.equal(res.projectedMultipleTenths,52n);
assert.equal(subCore.multipleText(res.projectedMultiple.num,res.projectedMultiple.den),'5.2×');
assert.equal(res.projectedPaidBack,true);

// Below 1x near boundary: $195 / $200 = 0.975 -> paidBack=false, never displays "1.0×"
const nearOne=subCore.compute({
  subscription:mkSub({monthlyFee:'200.00',billingDay:1,startDate:'2026-12-01'}),
  today:'2026-12-10', // 10 elapsed, 21 left, 31 total
  cost:mkCost([m0],[mkRow('2026-12-05',0,48750000)]) // 48.75M * $4 = $195
});
assert.equal(nearOne.equivalent,195n*S);
assert.equal(nearOne.paidBack,false);
assert.equal(subCore.multipleText(nearOne.multiple.num,nearOne.multiple.den),'0.98×');
// Projected: $195 * 31 / 10 / $200 = 3.0225 -> 3.0x
assert.equal(nearOne.projectedPaidBack,true);
assert.equal(subCore.multipleText(nearOne.projectedMultiple.num,nearOne.projectedMultiple.den),'3.0×');

// $199.90 / $200 -> '<1.0×' and paidBack=false
const almostOne=subCore.compute({
  subscription:mkSub({monthlyFee:'200.00',billingDay:1,startDate:'2026-12-01'}),
  today:'2026-12-10',
  cost:mkCost([m0],[mkRow('2026-12-05',0,49975000)]) // $199.90
});
assert.equal(almostOne.paidBack,false);
assert.equal(subCore.multipleText(almostOne.multiple.num,almostOne.multiple.den),'<1.0×');

// Upcoming subscription
const up=subCore.compute({
  subscription:mkSub({startDate:'2026-12-25',billingDay:1}),
  today:'2026-12-19',
  cost:mkCost([m0],[mkRow('2026-12-19',0,50000000)])
});
assert.equal(up.status,'upcoming');
assert.equal(up.equivalent,0n);
assert.equal(up.daysUntilStart,6);

// Ended subscription: post-endDate usage excluded
const ended=subCore.compute({
  subscription:mkSub({startDate:'2026-11-01',endDate:'2026-11-20',billingDay:1,monthlyFee:'100.00'}),
  today:'2026-12-19',
  cost:mkCost([m0],[
    mkRow('2026-11-10',0,30000000), // $120 included
    mkRow('2026-11-25',0,50000000), // after endDate -> excluded
  ])
});
assert.equal(ended.status,'ended');
assert.equal(ended.equivalent,120n*S);
assert.equal(ended.elapsedDays,20);
assert.equal(ended.daysLeft,0);
assert.equal(ended.daysEnded,29);
assert.equal(ended.paidBack,true);
assert.equal(subCore.multipleText(ended.multiple.num,ended.multiple.den),'1.2×');
""")

    def test_exact_bigint_money_and_currency_fallback(self):
        run_node(r"""
const m0=mkModel('opencode','glm-5.3','glm-5.3');
// Exact non-floating-point arithmetic: $0.10 + $0.20 === $0.30 (never 0.30000000000000004)
const centPrices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(m0)]:{rates:['0.10','0.20','0','0','0'],note:''}
}};
const res=subCore.compute({
  subscription:mkSub({sources:['opencode'],monthlyFee:'0.30',billingDay:1,startDate:'2026-12-01'}),
  today:'2026-12-01',
  cost:mkCost([m0],[mkRow('2026-12-01',0,1000000,1000000)]),
  config:centPrices
});
assert.equal(res.equivalent,300000000000n);
assert.equal(CostCore.moneyText(res.equivalent,'USD'),'$0.30');
assert.equal(res.paidBack,true);
assert.equal(subCore.multipleText(res.multiple.num,res.multiple.den),'1.0×');
assert.equal(subCore.feeText(200n*S),'$200');
assert.equal(subCore.feeText(19990000000000n),'$19.99');

// CNY config falls back to official USD reference prices ($1.40/M for glm-5.3 input)
const cnyConfig={v:1,currency:'CNY',reference:false,prices:{
  [CostCore.modelKey(m0)]:{rates:['999','999','999','999','999'],note:''}
}};
const fb=subCore.compute({
  subscription:mkSub({sources:['opencode'],monthlyFee:'10.00',billingDay:1,startDate:'2026-12-01'}),
  today:'2026-12-05',
  cost:mkCost([m0],[mkRow('2026-12-05',0,1000000)]),
  config:cnyConfig
});
assert.equal(fb.currencyFallback,true);
assert.equal(CostCore.moneyText(fb.equivalent,'USD'),'$1.40');
""")

    def test_whitelist_drops_unknown_and_rejects_overlong_and_enforces_20_cap(self):
        run_node(r"""
// Unknown fields at top level and item level are dropped; input is never mutated
const withUnknown=JSON.parse(JSON.stringify({
  v:1,
  extraTop:'should-drop',
  subscriptions:[
    {
      ...mkSub({monthlyFee:'0020.5',prefixes:['claude-opus-','claude-sonnet-']}),
      unknownField:'evil-payload',
      hugeUnknown:'x'.repeat(500)
    }
  ]
}));
const before=JSON.stringify(withUnknown);
const clean=subCore.sanitizeConfig(withUnknown);
assert.ok(clean);
assert.deepEqual(Object.keys(clean).sort(),['subscriptions','v']);
assert.equal(clean.subscriptions.length,1);
assert.deepEqual(Object.keys(clean.subscriptions[0]).sort(),
  ['billingDay','endDate','id','monthlyFee','name','prefixes','sources','startDate']);
assert.equal(clean.subscriptions[0].monthlyFee,'20.50');
assert.equal('unknownField' in clean.subscriptions[0],false);
assert.equal('extraTop' in clean,false);
assert.equal(JSON.stringify(withUnknown),before);
clean.subscriptions[0].name='mutated';
assert.equal(JSON.stringify(withUnknown),before);

// Prototype pollution JSON payload drops __proto__ safely
const protoPayload=JSON.parse('{"v":1,"subscriptions":[{"id":"s1","name":"Safe","monthlyFee":"20","billingDay":1,"sources":["claude"],"prefixes":[],"startDate":"2026-12-01","endDate":"","__proto__":{"polluted":true}}]}');
const cleanProto=subCore.sanitizeConfig(protoPayload);
assert.ok(cleanProto);
assert.equal(({}).polluted,undefined);
assert.equal(Object.prototype.hasOwnProperty.call(cleanProto.subscriptions[0],'__proto__'),false);

// Overlong fields are rejected/discarded
const overlongCases=[
  mkSub({id:'i'.repeat(65)}),
  mkSub({name:'n'.repeat(81)}),
  mkSub({monthlyFee:'1'.repeat(33)}),
  mkSub({sources:['s'.repeat(65)]}),
  mkSub({prefixes:['p'.repeat(65)]}),
  mkSub({startDate:'2026-12-01-extra'}),
  mkSub({endDate:'2026-12-31-extra'}),
];
for(const badItem of overlongCases){
  assert.equal(subCore.sanitizeSubscription(badItem),null);
  assert.equal(subCore.sanitizeConfig({v:1,subscriptions:[badItem]}),null);
}

// parsePrefixesInput also drops overlong prefixes (>64)
assert.deepEqual(subCore.parsePrefixesInput('claude-, '+'x'.repeat(65)+', glm-'),['claude-','glm-']);

// Other invalid cases
const badCases=[
  null, [], {}, {v:2,subscriptions:[]}, {v:1,subscriptions:'no'},
  {v:1,subscriptions:[mkSub({id:''})]},
  {v:1,subscriptions:[mkSub({name:'   '})]},
  {v:1,subscriptions:[mkSub({monthlyFee:'0'})]},
  {v:1,subscriptions:[mkSub({monthlyFee:'-20'})]},
  {v:1,subscriptions:[mkSub({monthlyFee:'19.999'})]},
  {v:1,subscriptions:[mkSub({billingDay:0})]},
  {v:1,subscriptions:[mkSub({billingDay:29})]},
  {v:1,subscriptions:[mkSub({billingDay:1.5})]},
  {v:1,subscriptions:[mkSub({billingDay:'15'})]},
  {v:1,subscriptions:[mkSub({sources:[]})]},
  {v:1,subscriptions:[mkSub({sources:['claude','claude']})]},
  {v:1,subscriptions:[mkSub({prefixes:['claude-','CLAUDE-']})]},
  {v:1,subscriptions:[mkSub({startDate:'2026-02-30'})]},
  {v:1,subscriptions:[mkSub({startDate:'2026-12-10',endDate:'2026-12-05'})]},
  {v:1,subscriptions:[mkSub({id:'dup'}),mkSub({id:'dup'})]},
  JSON.parse('{"v":1,"subscriptions":[{"__proto__":{}}]}')
];
for(const bad of badCases){
  assert.equal(subCore.sanitizeConfig(bad),null,JSON.stringify(bad));
}

// 20-subscription cap: 20 allowed, 21 rejected
assert.equal(subCore.MAX_SUBSCRIPTIONS,20);
const atCap={v:1,subscriptions:Array.from({length:20},(_,i)=>mkSub({id:'sub-'+i,name:'Sub '+i}))};
assert.ok(subCore.sanitizeConfig(atCap));
const overCap={v:1,subscriptions:Array.from({length:21},(_,i)=>mkSub({id:'sub-'+i,name:'Sub '+i}))};
assert.equal(subCore.sanitizeConfig(overCap),null);
""")


if __name__ == "__main__":
    unittest.main()
