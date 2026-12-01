import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PeakProposalTests(unittest.TestCase):
    def test_proposal_validation_and_offline_template(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable for FigAI unit checks")
        refs_path = ROOT / "presets" / "peak_references.json"
        script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
vm.runInThisContext(fs.readFileSync(path.join(process.cwd(), 'mcp/lib/ai.js'), 'utf8'));
const refs = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));
const opts = {references: refs, data_summary: {window: [280, 296]}};
const valid = {
  background: 'shirley', window: [280, 296],
  components: [{
    label: 'C-C', center: 284.8, center_bounds: [284, 285.5],
    fwhm: 1, fwhm_bounds: [0.5, 1.5], shape: 'pseudo_voigt',
    source_ids: ['unknown-source'], reason: 'test'
  }]
};
const checked = FigAI.validatePeakProposal(valid, opts);
if (checked.components[0].source_ids[0] !== 'model_inference') throw Error('citation fallback');
let rejected = false;
try { FigAI.validatePeakProposal(Object.assign({}, valid, {
  components: [Object.assign({}, valid.components[0], {center: 297})]
}), opts); } catch (_) { rejected = true; }
if (!rejected) throw Error('out-of-window center accepted');
const tpl = refs.templates.find(item => item.id === 'raman-carbon-dg');
const offline = FigAI.templatePeakProposal(tpl, [1100, 1800]);
if (offline.mode !== 'offline' || offline.components.length < 2) throw Error('offline template');
if (offline.label !== '按参考模板初始化（未用 AI）') throw Error('offline label');
const xps = FigAI.templatePeakProposal(
  refs.templates.find(item => item.id === 'xps-s2p-doped-carbon'), [160, 172],
  {includeOptional: ['金属硫化物 S²⁻']});
if (xps.constraints.length !== 3 || xps.constraints[0].area_ratio !== 0.5) {
  throw Error('doublet template constraints');
}
let checkedTemplates = 0;
refs.templates.filter(item => !item.guidance_only).forEach(template => {
  const proposal = FigAI.templatePeakProposal(
    template, template.window_eV || template.window_cm1,
    {includeOptional: (template.components || [])
      .filter(item => item.optional).map(item => item.label)});
  let cursor = 0;
  (template.components || []).forEach(source => {
    const first = proposal.components[cursor++];
    if (!first) throw Error('missing component from ' + template.id);
    const expectedSources = source.sources || template.sources;
    if (JSON.stringify(first.source_ids) !== JSON.stringify(expectedSources) ||
        first.evidence !== source.evidence) {
      throw Error('component provenance mismatch: ' + template.id + '/' + source.label);
    }
    const doublet = source.doublet && typeof source.doublet === 'object'
      ? source.doublet : (source.doublet === true ? template.doublet : null);
    if (doublet) {
      const partner = proposal.components[cursor++];
      const rule = proposal.constraints.find(item => item.reference === first.id);
      const ratio = doublet.area_ratio;
      if (!partner || !rule ||
          Math.abs(partner.center - first.center - doublet.splitting_eV) > 1e-9 ||
          rule.splitting_eV !== doublet.splitting_eV ||
          Math.abs(rule.area_ratio - ratio[1] / ratio[0]) > 1e-9) {
        throw Error('doublet constraint mismatch: ' + template.id + '/' + source.label);
      }
    }
  });
  if (cursor !== proposal.components.length) throw Error('unexpected component in ' + template.id);
  checkedTemplates++;
});
if (checkedTemplates !== refs.templates.filter(item => !item.guidance_only).length) {
  throw Error('not all non-guidance templates were tested');
}
const metalTemplate = refs.templates.find(item => item.id === 'xps-c1s-carbon-metal');
if (FigAI.templatePeakProposal(metalTemplate, metalTemplate.window_eV)
    .components.some(item => item.label.startsWith('K 2p'))) {
  throw Error('optional K 2p component enabled without confirmation');
}
const kComponent = metalTemplate.components.find(item =>
  item.optional && item.label.startsWith('K 2p'));
const k = FigAI.templatePeakProposal(metalTemplate, metalTemplate.window_eV,
  {includeOptional: [kComponent.label]});
const kMain = k.components.find(item => item.label.includes('K 2p') && item.label.includes('3/2'));
const kPartner = k.components.find(item => item.label.includes('K 2p') && item.label.includes('1/2'));
const kRule = k.constraints.find(item => item.reference === kMain.id);
if (!kPartner || !kRule || Math.abs(kPartner.center - kMain.center - 2.8) > 1e-9 ||
    Math.abs(kRule.area_ratio - 0.5) > 1e-9) throw Error('component-level K doublet');
const c1s = FigAI.templatePeakProposal(
  refs.templates.find(item => item.id === 'xps-c1s-carbon'), [282, 294]);
if (c1s.components[0].shape !== 'split_pseudo_voigt') throw Error('split PV approximation');
const prompt = FigAI.buildPeakProposalMessages({
  technique: 'xps', region: 'C1s', templateId: 'xps-c1s-carbon',
  references: refs, data_summary: {window: [280, 296]}
});
const promptData = JSON.parse(prompt[1].content);
if (promptData.references.templates.length !== 1 ||
    Object.keys(promptData.references.sources).length !== 4 ||
    promptData.references.doublet_rules) throw Error('peak prompt was not scoped');
if (!prompt[0].content.includes('charge_reference')) throw Error('uncorrected C1s prompt');
const correctedPrompt = FigAI.buildPeakProposalMessages({
  technique: 'xps', region: 'C1s', templateId: 'xps-c1s-carbon',
  references: refs, data_summary: {window: [280, 296],
    charge_corrected: {reference: 'C-C/C-H', target_eV: 284.8, shift_eV: -6.7}}
});
if (correctedPrompt[0].content.includes('尚未荷电校正')) {
  throw Error('corrected C1s incorrectly requests another charge reference');
}
const feMessages = FigAI.buildPeakProposalMessages({
  technique: 'xps', region: 'Fe 2p', templateId: 'xps-fe2p-guidance',
  references: refs, data_summary: {window: [700, 740]}
});
const feReferences = JSON.parse(feMessages[1].content).references;
if (!feMessages[0].content.includes('guidance_only=true') ||
    feReferences.templates.length !== 1 ||
    !feReferences.templates[0].elements) throw Error('guidance-only AI context missing');
const feProposal = {
  background: 'shirley', window: [700, 740],
  components: [{
    label: 'Fe 2p3/2', center: 710.7, center_bounds: [710, 711],
    fwhm: 1, fwhm_bounds: [0.5, 1.5], shape: 'pseudo_voigt',
    source_ids: ['sadezky2005']
  }]
};
const checkedFe = FigAI.validatePeakProposal(feProposal, {
  technique: 'xps', region: 'Fe 2p', templateId: 'xps-fe2p-guidance',
  references: refs, data_summary: {window: [700, 740]}
});
if (checkedFe.components[0].source_ids[0] !== 'model_inference') {
  throw Error('guidance proposal accepted a source outside its template');
}
feProposal.components[0].source_ids = ['biesinger2011'];
const citedFe = FigAI.validatePeakProposal(feProposal, {
  technique: 'xps', region: 'Fe 2p',
  references: refs, data_summary: {window: [700, 740]}
});
if (citedFe.components[0].source_ids[0] !== 'biesinger2011') {
  throw Error('guidance proposal rejected a template source');
}
const chargeReply = Object.assign({}, valid, {charge_reference: {
  component: 'C-C/C-H', measured_eV: 291.5, target_eV: 284.8
}});
const checkedCharge = FigAI.validatePeakProposal(chargeReply, {
  technique: 'xps', region: 'C1s', references: refs,
  data_summary: {window: [280, 296]}
});
if (checkedCharge.charge_reference.target_eV !== 284.8) throw Error('charge reference validation');
let missingChargeRejected = false;
try { FigAI.validatePeakProposal(valid, {
  technique: 'xps', region: 'C1s', references: refs,
  data_summary: {window: [280, 296]}
}); } catch (_) { missingChargeRejected = true; }
if (!missingChargeRejected) throw Error('uncorrected C1s without charge reference accepted');
(async () => {
  let calls = 0;
  FigAI.enabled = () => false;
  const offlineRequest = await FigAI.requestPeakProposal({
    technique: 'raman', templateId: 'raman-carbon-dg', references: refs,
    data_summary: {window: [1100, 1800]}
  });
  if (offlineRequest.mode !== 'offline') throw Error('offline request fallback');
  FigAI.enabled = () => true;
  const timeoutCalls = [];
  FigAI.chat = async (_messages, options) => {
    timeoutCalls.push(options.timeoutMs);
    return {text: calls++ === 0 ? '{"background":"bad"}' : JSON.stringify(valid)};
  };
  const repaired = await FigAI.requestPeakProposal({
    technique: 'xps', references: refs, data_summary: {window: [280, 296]}
  });
  if (!repaired.repaired || calls !== 2 ||
      timeoutCalls.length !== 2 || timeoutCalls.some(ms => ms < 180000)) {
    throw Error('single repair attempt / proposal timeout');
  }
  const repairedCalls = calls;
  calls = 0;
  FigAI.chat = async (_messages, options) => {
    timeoutCalls.push(options.timeoutMs);
    return {text: calls++ === 0 ? '{"background":"bad"}' : JSON.stringify(chargeReply)};
  };
  const uncorrected = await FigAI.requestPeakProposal({
    technique: 'xps', region: 'C1s', references: refs,
    data_summary: {window: [280, 296]}
  });
  if (uncorrected.charge_reference.target_eV !== 284.8 || calls !== 2 ||
      timeoutCalls.slice(-2).some(ms => ms < 180000)) {
    throw Error('uncorrected C1s charge proposal / timeout');
  }
  calls = 0;
  FigAI.chat = async (_messages, options) => {
    calls++;
    timeoutCalls.push(options.timeoutMs);
    return {text: JSON.stringify(valid)};
  };
  const corrected = await FigAI.requestPeakProposal({
    technique: 'xps', region: 'C1s', references: refs,
    data_summary: {window: [280, 296],
      charge_corrected: {reference: 'C-C/C-H', target_eV: 284.8, shift_eV: -6.7}}
  });
  if (corrected.charge_reference || calls !== 1) throw Error('corrected C1s proposal path');
  console.log(JSON.stringify({source: checked.components[0].source_ids[0],
    offline: offline.components.length, doublets: xps.constraints.length,
    repaired: repairedCalls, scopedTemplates: promptData.references.templates.length,
    templates: checkedTemplates}));
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        result = subprocess.run(
            [node, "-e", script, str(refs_path)], cwd=str(ROOT),
            check=False, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["source"], "model_inference")
        self.assertGreaterEqual(payload["offline"], 2)
        self.assertEqual(payload["doublets"], 3)
        self.assertEqual(payload["repaired"], 2)
        self.assertGreaterEqual(payload["templates"], 20)


if __name__ == "__main__":
    unittest.main()
