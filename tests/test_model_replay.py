"""Verify exact dashboard repricing against the production JS price core."""
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import _hermetic  # noqa: F401


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class ModelReplayTests(unittest.TestCase):
    def test_replay_never_turns_unknowns_into_savings(self):
        script = """
const assert = require('assert').strict;
require('./cost_core.js');
require('./replay.js');
const view = {supported:true, fullEstimate:true, currency:'USD', subtotal:3000000000000n,
              entries:[{partSums:[1000000n,0n,0n,0n,0n]},{partSums:[0n,0n,2000000n,0n,0n]}]};
const rates=['1.25','','0.125','',''];
const calc=(v=view,r=rates)=>TokensReplay.calculate(v,r);
assert.deepStrictEqual(calc(), {original:3000000000000n, estimated:1500000000000n,
                                delta:-1500000000000n, partial:false});
assert.equal(calc(view,['1','','0','','']).estimated,1000000000000n);
for (const rate of ['',null,'-1','abc']) {
  const result = calc(view,['1','',rate,'','']);
  assert.equal(result.estimated,null);
  assert.equal(result.delta,null);
}
for (const extra of [{currency:'EUR'},{fullEstimate:false}]) {
  const result=calc({...view,...extra});
  assert.equal(result.delta,null);
  assert.equal(result.estimated,1500000000000n);
}
for (const extra of [{unknownTokens:1n},{invalidRows:1},{totalIncomplete:true},
                     {entries:[]},{entries:[{...view.entries[0],hidden:true}]}]) {
  assert.deepStrictEqual(calc({...view,...extra}),{original:null,estimated:null,delta:null,partial:true});
}
const huge = 9007199254740993n;
assert.equal(calc({...view,entries:[{partSums:[huge,0n,0n,0n,0n]}]}).estimated,huge*1250000n);
"""
        root = Path(__file__).resolve().parents[1]
        subprocess.run(["node", "-e", script], check=True,
                       cwd=root / "src/tokens_cli/dashboard_assets", timeout=15)
