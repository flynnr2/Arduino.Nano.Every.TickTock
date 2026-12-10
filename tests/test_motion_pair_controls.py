"""Exercise all paired-report selectors using the installed JS engine, when available."""
import json
from pathlib import Path
import re
import shutil
import subprocess

import numpy as np
import pytest

from pendulum_analysis.suite.common import Settings
from pendulum_analysis.swing_components.motion_pairs import render
from test_swing_motion import frame, analyze


@pytest.mark.parametrize('optional', [False,True])
def test_shipped_interactive_controls_change_sections_and_views_without_nonfinite_values(tmp_path,optional):
    engine=shutil.which('node') or '/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc'
    if not Path(engine).is_file():
        pytest.skip('A local JavaScript engine is needed for control execution')
    cfg=Settings(motion_distributions=optional,motion_tail_pairs=(5,14) if optional else None,
                 motion_split_hours=.02)
    f=frame(180)
    f.tick_blocked_pps_s += np.sin(np.arange(len(f))*.31)*.0002
    f.loc[75,'calibrated_valid']=False  # Two sections with different exposure.
    tables,_=analyze(f,cfg)
    spec=render(tables,0,cfg,tmp_path)
    payload=json.loads(re.search(r'<script id="motion-pairs-e0--plot-data" type="application/json">(.*?)</script>',spec['html'])[1])
    assets=Path(__file__).resolve().parents[1]/'pendulum_analysis/swing_components/assets'
    harness=Path(__file__).with_name('motion_pair_controls.js').read_text()
    checks='''
healthy();
assert(elements.status.textContent.includes('complete cycles'),'Exposure missing');
const initial=elements.chart.innerHTML;
elements.compare.change('all'); healthy();
assert(elements.chart.innerHTML.includes('Dashed grey: comparison mean'),'Overlay missing');
elements.interval.change(elements.interval.options[1].value); healthy();
elements.basis.change('absolute'); healthy();
assert(elements.chart.innerHTML!==initial,'Units do not change the profile');
elements.view.change('evolution'); healthy();
assert(elements.chart.innerHTML.includes('<rect'),'Heatmap missing');
elements.view.change('asymmetry'); healthy();
assert(elements.basis.disabled,'Speed basis should be disabled for duration view');
assert(elements.chart.innerHTML.includes('mean blocked='),'Mean-duration context missing');
elements.section.change(elements.section.options.find(o=>o.value!==elements.section.value).value); healthy();
assert(elements.status.textContent.includes('Section '+elements.section.value),'Section selection not applied');
elements.view.change('profile'); healthy();
assert(!elements.basis.disabled,'Speed basis not restored');
if(PAYLOAD.distributions){
  elements.basis.change('residual'); healthy();
  elements.view.change('distribution'); healthy();
  assert(elements.shape.value==='box','Box must be the initial distribution');
  elements.shape.change('violin'); healthy();
  elements.focus.change('2'); healthy();
  assert(elements['interval-label'].hidden,'Single interval should be hidden for across-interval comparison');
  assert(elements.chart.innerHTML.includes('outliers='),'Distribution exposure missing');
  elements.focus.change('all');healthy();
  elements.interval.change(elements.interval.options[1].value);healthy();
  elements.basis.change('absolute');healthy();
}
'''
    script=tmp_path/'controls.js'
    script.write_text('const PAYLOAD='+json.dumps(payload)+';\n'+harness+'\n'+(assets/'motion_pairs.js').read_text()+'\n'+checks)
    result=subprocess.run([engine,str(script)],text=True,capture_output=True)
    assert result.returncode==0, result.stdout+result.stderr
