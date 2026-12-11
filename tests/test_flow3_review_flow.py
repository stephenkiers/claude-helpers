#!/usr/bin/env python3
"""
Tests for the review merge rules (#1053) that the review-flow fixes touch: the verifier prompt's account of unruled
reports, collapse on bad ids, the stage 1 survivor (kept as the reviewer wrote it), the stage 2 rebuild (severity,
lens, challenge, detail), group_verdict on unknown verdicts, and the journal decision for Contrarian Carl (carl_refusal).
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.steps import review, review_dedupe  # noqa: E402

h = Harness("Flow v3 review merge fixes (#1053)")


def fd(fid: str, lens: str = 'correctness', severity: str = 'low', title: str = 'Missing guard on input',
       line: int = 10, detail: str = 'd', suggestion: str = '', file: str = 'a.py', **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {'id': fid, 'lens': lens, 'severity': severity, 'title': title, 'line': line,
                           'detail': detail, 'suggestion': suggestion, 'file': file}
    out.update(extra)
    return out


def merged_of(findings: list, proposed: Any = None) -> Dict[str, Any]:
    out = review_dedupe.collapse(findings, proposed)
    assert len(out) == 1, out
    return out[0]


# ---- the verifier prompt -----------------------------------------------------------------------------------------

prompt_text = (ROOT / 'prompts' / 'flow3' / 'verifier.md').read_text(encoding='utf-8')
h.test_result("prompt: the verifier is not told that an unruled report counts as confirmed",
              'counts as confirmed' not in prompt_text)
h.test_result("prompt: the verifier is told that an unruled report is left out of the decision",
              'left out of the decision' in prompt_text)

# ---- collapse on bad ids degrades to unmerged copies ------------------------------------------------------------

dup = review_dedupe.collapse([fd('r1-1'), fd('r1-1')])
h.test_result("collapse: a duplicate id returns every finding unmerged, with no 'merged' key",
              len(dup) == 2 and all('merged' not in f for f in dup), str(dup))
empty = review_dedupe.collapse([fd(''), fd('r1-2', title='Other')])
h.test_result("collapse: an empty id returns every finding unmerged, with no 'merged' key",
              len(empty) == 2 and all('merged' not in f for f in empty), str(empty))

# ---- stage 1: the survivor keeps its own severity and detail ----------------------------------------------------

# Both copies are security, so they merge only as exact duplicates; the first one is kept, at medium.
stage1 = merged_of([fd('r1-1', lens='security', severity='medium', detail='mine'),
                    fd('r1-2', lens='security', severity='high', detail='mine')])
h.test_result("stage 1: the kept report keeps its own severity and detail until verification",
              stage1['id'] == 'r1-1' and stage1['severity'] == 'medium' and stage1['detail'] == 'mine'
              and 'Also reported as' not in stage1['detail'], str(stage1))
h.test_result("stage 1: the absorbed copy appears once, in merged_from, and in merged",
              stage1['merged'] == ['r1-2'] and [m['id'] for m in stage1['merged_from']] == ['r1-2'], str(stage1))

# ---- stage 2: severity, detail and lens after verification -------------------------------------------------------

sev = merged_of([fd('r1-1', lens='security', severity='medium', detail='mine'),
                 fd('r1-2', lens='security', severity='high', detail='mine')])
sev['member_verdicts'] = {'r1-1': 'confirmed', 'r1-2': 'refuted'}
review_dedupe.finish_merged(sev)
h.test_result("stage 2: a refuted high copy does not raise the severity; the highest live report is medium",
              sev['severity'] == 'medium', str(sev))

crit = merged_of([fd('r1-1', lens='security', severity='medium', detail='mine'),
                  fd('r1-2', lens='security', severity='critical', detail='mine')])
crit['member_verdicts'] = {'r1-1': 'confirmed', 'r1-2': 'refuted'}
review_dedupe.finish_merged(crit)
h.test_result("stage 2: collapse then finish_merged keeps a confirmed medium report medium past a refuted critical copy",
              crit['severity'] == 'medium', str(crit))

# A low, non-security survivor (the highest severity in the group) with a refuted absorbed copy whose detail is
# multi-line. The survivor's own line that starts with the phrase must survive, and no absorbed text must remain.
det = merged_of([fd('r1-1', severity='high', detail='Also reported as r9 is my own note'),
                 fd('r1-2', severity='low', detail='absorbed line one\nabsorbed line two')])
det['member_verdicts'] = {'r1-1': 'confirmed', 'r1-2': 'refuted'}
review_dedupe.finish_merged(det)
h.test_result("stage 2: the reviewer's own 'Also reported as' line survives, and a refuted copy's text is gone",
              det['detail'] == 'Also reported as r9 is my own note' and 'absorbed' not in det['detail'], str(det))

# Kept report refuted; the absorbed copy the finding is rebuilt from supplies title and lens, and both reporters'
# lenses stay visible. The refuted kept report's challenge is dropped with it.
rb = merged_of([fd('r1-1', lens='security', detail='x', challenge='Carl disputes this: a'),
                fd('r1-2', lens='correctness', detail='x'),
                fd('r1-3', lens='security', detail='x', challenge='Carl disputes this: b')])
rb['member_verdicts'] = {'r1-1': 'refuted', 'r1-2': 'confirmed', 'r1-3': 'refuted'}
review_dedupe.finish_merged(rb)
h.test_result("stage 2: a rebuilt finding takes its lens from the copy it is rebuilt from",
              rb['lens'] == 'correctness' and rb['id'] == 'r1-1', str(rb))
h.test_result("stage 2: merged_lenses keeps every other reporter's lens, excluding the new lens",
              rb.get('merged_lenses') == ['security'] and 'security' in review_dedupe.lenses_of(rb), str(rb))
h.test_result("stage 2: the challenge keeps only the disputes of live ids",
              'challenge' not in rb, str(rb))

# ---- group_verdict with unknown verdicts ------------------------------------------------------------------------

bogus_only = {'id': 'r1-1', 'merged': ['r1-2']}
h.test_result("group_verdict: a bogus kept verdict with an unruled absorbed copy decides nothing",
              review_dedupe.group_verdict(bogus_only, {'r1-1': {'verdict': 'bogus'}}) is None)
bogus_conf = review_dedupe.group_verdict(
    bogus_only, {'r1-1': {'verdict': 'bogus'}, 'r1-2': {'verdict': 'confirmed', 'evidence': 'e'}})
h.test_result("group_verdict: a bogus kept verdict is unruled and the confirmed absorbed copy decides",
              bogus_conf is not None and bogus_conf['verdict'] == 'confirmed'
              and bogus_conf['member_verdicts'].get('r1-1') == 'unruled', str(bogus_conf))

# ---- Carl's refusal decision ------------------------------------------------------------------------------------

carl_findings = [fd('r1-1', line=10), fd('r1-2', line=18), fd('r1-5', line=3, title='Unrelated thing', lens='style')]
h.test_result("carl_refusal: Carl's pair that passes the raw check but fails the joined check is refused",
              review_dedupe.carl_refusal([{'ids': ['r1-1', 'r1-5']}], carl_findings) == 'failed the check')
carl_out = review_dedupe.collapse(carl_findings, [['r1-1', 'r1-5']])
h.test_result("carl_refusal: a refused Carl proposal joins nothing",
              all(f.get('merged_by') != 'carl' for f in carl_out), str(carl_out))
h.test_result("carl_refusal: nothing proposed is not a refusal",
              review_dedupe.carl_refusal(None, carl_findings) == '' and review_dedupe.carl_refusal([], carl_findings) == '')
h.test_result("carl_refusal: a malformed proposal is reported as malformed",
              review_dedupe.carl_refusal('junk', carl_findings) == 'malformed')

# ---- the journal line for a refused Carl proposal (review._carl, with Carl's call and the journal stubbed) --------

REFUSED_LINE = 'Contrarian Carl proposed duplicate groups but they were refused'


def run_carl(duplicates: Any) -> List[str]:
    """Run review._carl once with Carl answering `duplicates`; return the journal lines it wrote."""
    lines: List[str] = []
    saved = (review.record.journal, review.voice.directions_text, review.common.reviewers,
             review.common.persona_text, review.prompts.render, review._call_all)
    findings = [fd('r1-1', title='T8 points to a check.py that is not in the change', line=3),
                fd('r1-2', title='T8 references a check.py that is not part of this change', line=3),
                fd('r1-3', title='Unrelated thing', lens='style', line=3)]
    try:
        review.record.journal = lambda flow, text: lines.append(text)
        review.voice.directions_text = lambda flow: ''
        review.common.reviewers = lambda stage: [{'name': review.CARL}]
        review.common.persona_text = lambda entry: ''
        review.prompts.render = lambda name, **kw: 'prompt'
        review._call_all = lambda ctx, specs: [{'findings': [], 'challenges': [], 'duplicates': duplicates}]
        review._carl(SimpleNamespace(flow=None, worktree=Path('.')), 1, findings, '', [])
    finally:
        (review.record.journal, review.voice.directions_text, review.common.reviewers,
         review.common.persona_text, review.prompts.render, review._call_all) = saved
    return lines


malformed_lines = run_carl('junk')
h.test_result("carl journal: a malformed duplicates value writes the malformed refusal line",
              any(REFUSED_LINE + ' (malformed)' in ln for ln in malformed_lines), str(malformed_lines))
failed_lines = run_carl([{'ids': ['r1-1', 'r1-3']}])
h.test_result("carl journal: a proposal that fails the check writes the failed-the-check refusal line",
              any(REFUSED_LINE + ' (failed the check)' in ln for ln in failed_lines), str(failed_lines))
none_lines = run_carl(None)
h.test_result("carl journal: no duplicates writes no refusal line",
              not any(REFUSED_LINE in ln for ln in none_lines), str(none_lines))
valid_lines = run_carl([{'ids': ['r1-1', 'r1-2']}])
h.test_result("carl journal: a valid group writes no refusal line",
              not any(REFUSED_LINE in ln for ln in valid_lines), str(valid_lines))
h.test_result("carl_refusal: a proposal on findings that share an id is reported as ids not unique",
              review_dedupe.carl_refusal([{'ids': ['r1-1', 'r1-2']}], [fd('r1-1'), fd('r1-1')]) == 'ids not unique')

# ---- severity and challenges through the real collapse -> finish_merged path (not hand-built findings) ------------

sev_kept = merged_of([fd('r1-1', lens='security', severity='medium', detail='d'),
                      fd('r1-2', lens='security', severity='critical', detail='d')])
sev_kept['member_verdicts'] = {'r1-1': 'confirmed', 'r1-2': 'refuted'}
review_dedupe.finish_merged(sev_kept)
h.test_result("stage 2: a confirmed medium kept report stays medium when a refuted critical copy was absorbed",
              sev_kept['id'] == 'r1-1' and sev_kept['severity'] == 'medium', str(sev_kept))

live_pipe = merged_of([fd('r1-1', lens='security', detail='d', challenge='x | y'),
                       fd('r1-2', lens='security', detail='d')])
live_pipe['member_verdicts'] = {'r1-1': 'confirmed', 'r1-2': 'confirmed'}
review_dedupe.finish_merged(live_pipe)
h.test_result("stage 2: a live member's challenge containing ' | ' survives whole",
              live_pipe.get('challenge') == 'r1-1: x | y', str(live_pipe))

refuted_copy = merged_of([fd('r1-1', lens='security', detail='d', challenge='Carl a'),
                          fd('r1-2', lens='security', detail='d', challenge='Carl b')])
refuted_copy['member_verdicts'] = {'r1-1': 'confirmed', 'r1-2': 'refuted'}
review_dedupe.finish_merged(refuted_copy)
h.test_result("stage 2: a refuted absorbed copy's challenge is dropped while the kept id is live",
              refuted_copy.get('challenge') == 'r1-1: Carl a', str(refuted_copy))

h.summarize_and_exit()
