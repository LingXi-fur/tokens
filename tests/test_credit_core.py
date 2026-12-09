"""Synthetic contracts for the prepaid/promotional credit expiry core."""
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
                          for name in ("cost_core.js", "credit_core.js"))
    return iso_re + "\n" + helpers + "\n" + assets + r"""
const creditCore=CreditCore.create({CostCore,isoDayValid,addISODays});
const assert=require('node:assert/strict');
const S=1000000000000n;
const mkModel=(source,model,identity=model,hidden=false)=>({source,model,identity,hidden});
const mkRow=(day,idx,inp,out=0,cr=0,cw=0,th=0,uncertain=false)=>[day,idx,[inp,out,cr,cw,th],inp+out+cr+cw+th,1,uncertain];
const mkCost=(models,rows,extra={})=>({schema:1,components:CostCore.parts.slice(),models,rows,...extra});
const mkCredit=(overrides={})=>({
  id:'cr-1',
  name:'OpenCode Promo',
  sources:['opencode'],
  prefixes:[],
  unit:'usd',
  amount:'100.00',
  startDate:'2026-12-01',
  endDate:'2026-12-10',
  ...overrides
});
"""


def run_node(body):
    result = _node.run_node(harness() + body, cwd=ROOT,
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise AssertionError(result.stderr[-4000:])


class CreditAssetTests(unittest.TestCase):
    def test_credit_core_exists(self):
        self.assertTrue((ASSETS / "credit_core.js").is_file())


@unittest.skipUnless(HAVE_NODE, "Node.js is required")
class CreditCoreTests(unittest.TestCase):
    def test_usd_and_token_modes_use_exact_bigint_math(self):
        run_node(r"""
const m0=mkModel('opencode','deepseek-v4-flash','deepseek-v4-flash');
const prices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(m0)]:{rates:['1','0','0','0','0'],note:''}
}};
// 10 days total: Dec 1..Dec 10. Today Dec 5 (5 elapsed, 5 left).
// $10/day for 5 days = $50 used, $50 left -> exact $0 projected remaining.
const rows=['2026-12-01','2026-12-02','2026-12-03','2026-12-04','2026-12-05']
  .map(d=>mkRow(d,0,10000000));
const usdRes=creditCore.compute({
  credit:mkCredit({unit:'usd',amount:'100.00'}),
  today:'2026-12-05',
  cost:mkCost([m0],rows),
  config:prices
});
assert.equal(usdRes.ok,true);
assert.equal(usdRes.used,50n*S);
assert.equal(usdRes.remaining,50n*S);
assert.equal(usdRes.elapsedDays,5);
assert.equal(usdRes.daysLeft,5);
assert.equal(usdRes.rateWindowDays,5);
assert.equal(usdRes.dailyRate.num,50n*S);
assert.equal(usdRes.dailyRate.den,5n);
assert.equal(usdRes.outcome,'on_track');
assert.equal(usdRes.shouldAlert,false);
assert.equal(usdRes.unpricedTokens,0n);

// Exact non-floating-point arithmetic: $0.10 + $0.20 === $0.30 (never 0.30000000000000004)
const pricesCent={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(m0)]:{rates:['0.10','0.20','0','0','0'],note:''}
}};
const centRes=creditCore.compute({
  credit:mkCredit({unit:'usd',amount:'1.00',startDate:'2026-12-05',endDate:'2026-12-06'}),
  today:'2026-12-05',
  cost:mkCost([m0],[mkRow('2026-12-05',0,1000000,1000000)]),
  config:pricesCent
});
assert.equal(centRes.used,300000000000n);
assert.equal(CostCore.moneyText(centRes.used,'USD'),'$0.30');
assert.equal(CostCore.moneyText(centRes.remaining,'USD'),'$0.70');

// Token mode: 50M allowance, 10M used across 5 days -> 2M/day -> 5 days left -> 30M projected leftover
const tokRes=creditCore.compute({
  credit:mkCredit({unit:'tokens',amount:'50000000',startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost:mkCost([m0],['2026-12-01','2026-12-02','2026-12-03','2026-12-04','2026-12-05'].map(d=>mkRow(d,0,2000000))),
  config:prices
});
assert.equal(tokRes.ok,true);
assert.equal(tokRes.used,10000000n);
assert.equal(tokRes.remaining,40000000n);
assert.equal(tokRes.outcome,'leftover');
assert.equal(creditCore.rationalTokensRound(tokRes.projectedRemaining.num,tokRes.projectedRemaining.den),30000000n);
assert.equal(creditCore.rationalTokensRound(tokRes.extraPerDay.num,tokRes.extraPerDay.den),6000000n);
assert.equal(tokRes.shouldAlert,true);
assert.equal(tokRes.unpricedTokens,0n);

// Token input parser: supports commas and K/M/B without float error
assert.equal(creditCore.parseTokenInput('50,000,000').text,'50000000');
assert.equal(creditCore.parseTokenInput('50M').text,'50000000');
assert.equal(creditCore.parseTokenInput('1.5M').text,'1500000');
assert.equal(creditCore.parseTokenInput('250k').text,'250000');
assert.equal(creditCore.parseTokenInput('1.25B').text,'1250000000');
assert.equal(creditCore.parseTokenInput('1.5').ok,false);
assert.equal(creditCore.parseTokenInput('0').ok,false);
assert.equal(creditCore.parseTokenInput('-5M').ok,false);

// CNY ledger config falls back to official USD reference prices for USD credits
const glm=mkModel('opencode','glm-5.3','glm-5.3');
const cnyConfig={v:1,currency:'CNY',reference:false,prices:{
  [CostCore.modelKey(glm)]:{rates:['999','999','999','999','999'],note:''}
}};
const fbRes=creditCore.compute({
  credit:mkCredit({unit:'usd',amount:'100.00',startDate:'2026-12-05',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost:mkCost([glm],[mkRow('2026-12-05',0,1000000)]),
  config:cnyConfig
});
assert.equal(fbRes.currencyFallback,true);
assert.equal(CostCore.moneyText(fbRes.used,'USD'),'$1.40'); // official Z.ai glm-5.3 input rate
""")

    def test_source_and_prefix_scope_matching_including_other_identity(self):
        run_node(r"""
// Two different models folded into identity='other' inside the same source
const ds=mkModel('opencode','deepseek-v4-pro','other');
const glm=mkModel('opencode','GLM-5.3','other');
const kimi=mkModel('opencode','kimi-k3','other');
const claudeDs=mkModel('claude','deepseek-v4-pro','other');
const models=[ds,glm,kimi,claudeDs];
const prices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(ds)]:{rates:['2','0','0','0','0'],note:''},
  [CostCore.modelKey(glm)]:{rates:['3','0','0','0','0'],note:''},
  [CostCore.modelKey(kimi)]:{rates:['5','0','0','0','0'],note:''},
  [CostCore.modelKey(claudeDs)]:{rates:['7','0','0','0','0'],note:''}
}};
const rows=[
  mkRow('2026-12-05',0,1000000), // opencode deepseek -> $2
  mkRow('2026-12-05',1,1000000), // opencode GLM -> $3
  mkRow('2026-12-05',2,1000000), // opencode kimi -> $5 (must NOT match deepseek-/glm-)
  mkRow('2026-12-05',3,1000000), // claude deepseek -> $7 (must NOT match opencode-only)
];
const cost=mkCost(models,rows);
// Match opencode + prefixes ['deepseek-', 'glm-'] (case-insensitive)
const res1=creditCore.compute({
  credit:mkCredit({sources:['opencode'],prefixes:['deepseek-','glm-'],startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost,
  config:prices
});
assert.equal(res1.used,5n*S); // $2 + $3 only!

// Multi-source ['opencode','claude'] + prefix ['deepseek-'] -> $2 + $7 = $9
const res2=creditCore.compute({
  credit:mkCredit({sources:['opencode','claude'],prefixes:['deepseek-'],startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost,
  config:prices
});
assert.equal(res2.used,9n*S);

// Empty prefixes matches all models in selected source: $2 + $3 + $5 = $10
const res3=creditCore.compute({
  credit:mkCredit({sources:['opencode'],prefixes:[],startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost,
  config:prices
});
assert.equal(res3.used,10n*S);
""")

    def test_rate_window_under_and_over_seven_days(self):
        run_node(r"""
const m0=mkModel('opencode','m','m');
const prices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(m0)]:{rates:['1','0','0','0','0'],note:''}
}};
// Under 7 days: start Dec 7, today Dec 9 -> elapsedDays = 3, rateWindowDays = 3
const shortRes=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-07',endDate:'2026-12-19'}),
  today:'2026-12-09',
  cost:mkCost([m0],[mkRow('2026-12-07',0,3000000),mkRow('2026-12-09',0,6000000)]), // $9 over 3 days = $3/day
  config:prices
});
assert.equal(shortRes.elapsedDays,3);
assert.equal(shortRes.rateWindowDays,3);
assert.equal(creditCore.rationalMoneyText(shortRes.dailyRate.num,shortRes.dailyRate.den),'$3.00');

// Single day: start === today -> elapsedDays = 1, rateWindowDays = 1
const oneDay=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-09',endDate:'2026-12-19'}),
  today:'2026-12-09',
  cost:mkCost([m0],[mkRow('2026-12-09',0,5000000)]),
  config:prices
});
assert.equal(oneDay.elapsedDays,1);
assert.equal(oneDay.rateWindowDays,1);
assert.equal(creditCore.rationalMoneyText(oneDay.dailyRate.num,oneDay.dailyRate.den),'$5.00');

// Over 7 days: start Nov 25, today Dec 9 -> elapsedDays = 15, rateWindowDays = 7 (Dec 3..Dec 9)
// Put $50 on Nov 26 (outside 7d window) and $14 on Dec 8 (inside 7d window) -> total used $64, 7d avg $2/day
const longRes=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-11-25',endDate:'2026-12-19'}),
  today:'2026-12-09',
  cost:mkCost([m0],[mkRow('2026-11-26',0,50000000),mkRow('2026-12-08',0,14000000)]),
  config:prices
});
assert.equal(longRes.used,64n*S);
assert.equal(longRes.elapsedDays,15);
assert.equal(longRes.rateWindowDays,7);
assert.equal(creditCore.rationalMoneyText(longRes.dailyRate.num,longRes.dailyRate.den),'$2.00');
""")

    def test_three_forecast_outcomes_and_alert_boundaries(self):
        run_node(r"""
const m0=mkModel('opencode','m','m');
const prices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(m0)]:{rates:['1','0','0','0','0'],note:''}
}};
// 1) Early depletion: $100 credit, start Dec 1, today Dec 5, end Dec 15 (10d left)
// Spent $50 in 5 days -> $10/day -> $50 remaining finishes in 5 days -> Dec 10 (< Dec 15)
const early=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-15'}),
  today:'2026-12-05',
  cost:mkCost([m0],[mkRow('2026-12-05',0,50000000)]),
  config:prices
});
assert.equal(early.outcome,'early');
assert.equal(early.depletionDate,'2026-12-10');
assert.equal(early.shouldAlert,false);

// 2) Leftover: $500 credit, start Dec 1, today Dec 5, end Dec 10 (5d left)
// Spent $100 in 5 days -> $20/day -> 5d more = $100 -> projected remaining $300, extra $60/day
const leftover=creditCore.compute({
  credit:mkCredit({amount:'500.00',startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost:mkCost([m0],[mkRow('2026-12-05',0,100000000)]),
  config:prices
});
assert.equal(leftover.outcome,'leftover');
assert.equal(creditCore.rationalMoneyText(leftover.projectedRemaining.num,leftover.projectedRemaining.den),'$300.00');
assert.equal(creditCore.rationalMoneyText(leftover.extraPerDay.num,leftover.extraPerDay.den),'$60.00');
assert.equal(leftover.shouldAlert,true); // 5d left <= 7 and 300/500 = 60% > 10%

// 3) On track: exact finish ($50 used in 5d, $10/d, 5d left -> $0 left)
const onTrackExact=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost:mkCost([m0],[mkRow('2026-12-05',0,50000000)]),
  config:prices
});
assert.equal(onTrackExact.outcome,'on_track');
assert.equal(onTrackExact.shouldAlert,false);

// On track: small leftover <= 5% ($48 used in 5d -> $9.6/d -> 5d more = $48 -> $4 = 4% left)
const onTrackSmall=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost:mkCost([m0],[mkRow('2026-12-05',0,48000000)]),
  config:prices
});
assert.equal(onTrackSmall.outcome,'on_track');
assert.equal(onTrackSmall.shouldAlert,false);

// Alert boundary: daysLeft === 8 -> NO alert even with huge leftover
const day8=creditCore.compute({
  credit:mkCredit({amount:'500.00',startDate:'2026-12-01',endDate:'2026-12-13'}),
  today:'2026-12-05', // 8 days left
  cost:mkCost([m0],[]),
  config:prices
});
assert.equal(day8.daysLeft,8);
assert.equal(day8.outcome,'leftover');
assert.equal(day8.shouldAlert,false);

// Alert boundary: daysLeft === 7, projected remaining === exactly 10% -> NO alert (must exceed 10%)
// $100 credit, start Dec 1, today Dec 2 (2d elapsed), end Dec 9 (7d left).
// Want remaining - (used/2)*7 = 10 -> 100 - used*(1 + 3.5) = 10 -> used * 4.5 = 90 -> used = $20!
const exact10=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-09'}),
  today:'2026-12-02',
  cost:mkCost([m0],[mkRow('2026-12-02',0,20000000)]),
  config:prices
});
assert.equal(exact10.daysLeft,7);
assert.equal(exact10.projectedRemaining.num*10n,exact10.limit*exact10.projectedRemaining.den);
assert.equal(exact10.shouldAlert,false);

// Slightly less used ($19.99) -> projected remaining > 10% -> ALERT!
const over10=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-09'}),
  today:'2026-12-02',
  cost:mkCost([m0],[mkRow('2026-12-02',0,19990000)]),
  config:prices
});
assert.equal(over10.shouldAlert,true);

// Expires today (daysLeft === 0) with 20% left -> ALERT!
const expiresToday=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-09'}),
  today:'2026-12-09',
  cost:mkCost([m0],[mkRow('2026-12-05',0,80000000)]),
  config:prices
});
assert.equal(expiresToday.daysLeft,0);
assert.equal(expiresToday.outcome,'leftover');
assert.equal(expiresToday.shouldAlert,true);

// Already exhausted -> no alert
const exhausted=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-09'}),
  today:'2026-12-08',
  cost:mkCost([m0],[mkRow('2026-12-05',0,120000000)]),
  config:prices
});
assert.equal(exhausted.outcome,'exhausted');
assert.equal(exhausted.remainingClamped,0n);
assert.equal(exhausted.shouldAlert,false);
""")

    def test_expired_and_upcoming_credits(self):
        run_node(r"""
const m0=mkModel('opencode','m','m');
const prices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(m0)]:{rates:['1','0','0','0','0'],note:''}
}};
// Expired: start Nov 1, end Nov 30, today Dec 9. Post-expiry row on Dec 2 must NOT count.
const exp=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-11-01',endDate:'2026-11-30'}),
  today:'2026-12-09',
  cost:mkCost([m0],[mkRow('2026-11-15',0,40000000),mkRow('2026-12-02',0,50000000)]),
  config:prices
});
assert.equal(exp.status,'expired');
assert.equal(exp.outcome,'expired');
assert.equal(exp.used,40n*S);
assert.equal(exp.remaining,60n*S);
assert.equal(exp.daysLeft,0);
assert.equal(exp.daysExpired,9);
assert.equal(exp.shouldAlert,false);

// Upcoming: start Dec 15, end Dec 31, today Dec 9
const up=creditCore.compute({
  credit:mkCredit({amount:'100.00',startDate:'2026-12-15',endDate:'2026-12-31'}),
  today:'2026-12-09',
  cost:mkCost([m0],[mkRow('2026-12-09',0,40000000)]),
  config:prices
});
assert.equal(up.status,'upcoming');
assert.equal(up.outcome,'upcoming');
assert.equal(up.used,0n);
assert.equal(up.daysUntilStart,6);
assert.equal(up.shouldAlert,false);
""")

    def test_unpriced_usage_is_reported_in_usd_mode(self):
        run_node(r"""
const priced=mkModel('opencode','glm-5.3','glm-5.3');
const unpriced=mkModel('opencode','custom-mystery-model','custom-mystery-model');
const hidden=mkModel('opencode','hidden-m','hidden-m',true);
const prices={v:1,currency:'USD',reference:false,prices:{
  [CostCore.modelKey(priced)]:{rates:['1','0','0','0','0'],note:''}
}};
const cost=mkCost([priced,unpriced,hidden],[
  mkRow('2026-12-05',0,5000000),          // $5 priced
  mkRow('2026-12-05',1,2000000,500000),   // 2.5M unpriced (no rate)
  mkRow('2026-12-05',2,300000),           // 300K hidden (unpriced)
  mkRow('2026-12-05',0,100000,0,0,0,0,true) // 100K uncertain (unpriced)
]);
const usd=creditCore.compute({
  credit:mkCredit({unit:'usd',amount:'100.00',startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost,
  config:prices
});
assert.equal(usd.used,5n*S);
assert.equal(usd.unpricedTokens,2900000n); // 2,500,000 + 300,000 + 100,000

// Token mode counts all tokens and does not flag unpriced
const tok=creditCore.compute({
  credit:mkCredit({unit:'tokens',amount:'50000000',startDate:'2026-12-01',endDate:'2026-12-10'}),
  today:'2026-12-05',
  cost,
  config:prices
});
assert.equal(tok.used,7900000n);
assert.equal(tok.unpricedTokens,0n);
""")

    def test_corrupt_config_rejection_and_immutability(self):
        run_node(r"""
const valid={v:1,credits:[mkCredit({amount:'0010.5',prefixes:['glm-','deepseek-']})]};
const before=JSON.stringify(valid);
const clean=creditCore.sanitizeConfig(valid);
assert.ok(clean);
assert.equal(clean.credits[0].amount,'10.50');
assert.equal(JSON.stringify(valid),before);
clean.credits[0].name='mutated';
assert.equal(JSON.stringify(valid),before);

const badCases=[
  null, [], {}, {v:2,credits:[]}, {v:1,credits:[],extra:1}, {v:1,credits:'no'},
  {v:1,credits:[{...mkCredit(),extra:true}]},
  {v:1,credits:[mkCredit({id:''})]},
  {v:1,credits:[mkCredit({name:'   '})]},
  {v:1,credits:[mkCredit({sources:[]})]},
  {v:1,credits:[mkCredit({sources:['opencode','opencode']})]},
  {v:1,credits:[mkCredit({prefixes:['glm-','GLM-']})]},
  {v:1,credits:[mkCredit({unit:'eur'})]},
  {v:1,credits:[mkCredit({unit:'usd',amount:'0'})]},
  {v:1,credits:[mkCredit({unit:'usd',amount:'-5'})]},
  {v:1,credits:[mkCredit({unit:'usd',amount:'1.234'})]},
  {v:1,credits:[mkCredit({unit:'tokens',amount:'0'})]},
  {v:1,credits:[mkCredit({unit:'tokens',amount:'1.5'})]},
  {v:1,credits:[mkCredit({startDate:'2026-02-30'})]},
  {v:1,credits:[mkCredit({startDate:'2026-12-10',endDate:'2026-12-05'})]},
  {v:1,credits:[mkCredit({id:'dup'}),mkCredit({id:'dup'})]},
  JSON.parse('{"v":1,"credits":[{"__proto__":{}}]}')
];
for(const bad of badCases){
  assert.equal(creditCore.sanitizeConfig(bad),null,JSON.stringify(bad));
}

// Capacity cap: MAX_CREDITS allowed, MAX_CREDITS+1 rejected
const full={v:1,credits:Array.from({length:creditCore.MAX_CREDITS},(_,i)=>mkCredit({id:'cr-'+i}))};
assert.ok(creditCore.sanitizeConfig(full));
const over={v:1,credits:Array.from({length:creditCore.MAX_CREDITS+1},(_,i)=>mkCredit({id:'cr-'+i}))};
assert.equal(creditCore.sanitizeConfig(over),null);

// computeAll sorts alerting active first, then active, then upcoming, then expired
const sorted=creditCore.computeAll({
  credits:[
    mkCredit({id:'exp',name:'Expired',startDate:'2026-11-01',endDate:'2026-11-30'}),
    mkCredit({id:'up',name:'Upcoming',startDate:'2026-12-20',endDate:'2026-12-30'}),
    mkCredit({id:'act',name:'Active Far',startDate:'2026-12-01',endDate:'2026-12-30'}),
    mkCredit({id:'alr',name:'Alert Soon',startDate:'2026-12-01',endDate:'2026-12-09'})
  ],
  today:'2026-12-05',
  cost:mkCost([],[]),
  config:CostCore.defaultConfig()
});
assert.deepEqual(sorted.map(r=>r.credit.id),['alr','act','up','exp']);
""")


if __name__ == "__main__":
    unittest.main()
