"""
JSON schemas for every model call's structured output, plus the small validator the driver runs on
what comes back (the CLI's own validation is not treated as a contract; see docs/v3/probes.md).

Schemas stay within a plain subset: object, array, string, boolean, integer, number, enum, required,
additionalProperties, minItems, minLength.
"""

from typing import Any, Dict, List, Optional

Schema = Dict[str, Any]

_KINDS = ["purpose", "architecture", "behaviour", "risk", "detail", "fact"]
# What a worker that cannot finish from where it is says it needs (heal.BLOCKED_NEEDS says how the driver routes each).
BLOCKED_NEEDS = ("shell", "other_file", "environment", "human")


def _obj(props: Dict[str, Schema], required: Optional[List[str]] = None) -> Schema:
    return {
        "type": "object",
        "properties": props,
        "required": list(props.keys()) if required is None else required,
        "additionalProperties": False,
    }


def _arr(items: Schema, min_items: int = 0) -> Schema:
    out: Schema = {"type": "array", "items": items}
    if min_items:
        out["minItems"] = min_items
    return out


_STR: Schema = {"type": "string"}
_TEXT: Schema = {"type": "string", "minLength": 1}
_BOOL: Schema = {"type": "boolean"}
_INT: Schema = {"type": "integer"}

# An option an expert rejects, and what goes wrong under it.
_CRITICISM: Schema = _obj({"option": _TEXT, "problem": _TEXT})

# One expert's view on a question. The extra keys are optional: criticisms of rejected options, its reply
# after the rebuttal round, whether it held or moved, and what it was before it moved.
_VIEW: Schema = _obj(
    {
        "expert": _TEXT,
        "favours": _TEXT,
        "why": _TEXT,
        "criticisms": _arr(_CRITICISM),
        "reply": _STR,
        "stance": {"type": "string", "enum": ["hold", "moved", "absent", ""]},
        "was": _STR,
        "absent_reason": _STR,
    },
    required=["expert", "favours", "why"],
)

# A question a step returns instead of asking the human (PLAN.md section 6). The resolver decides who
# answers it. Every part of the card the human will read must be here.
QUESTION: Schema = _obj(
    {
        "id": _TEXT,
        "question": _TEXT,  # the decision, one sentence, plain words
        "context": _TEXT,  # what the step was doing when this came up, naming the file or behaviour
        "options": _arr(
            _obj(
                {
                    "id": _TEXT,
                    "label": _TEXT,
                    "consequence": _TEXT,
                    # impact: what the human gets or risks under this option, in business terms; optional, so
                    # older cards validate
                    "impact": _STR,
                    # risk: what can go wrong if this option is picked; shown apart from the consequence, never cut
                    "risk": _STR,
                    # affects: other tickets this option changes, {issue, how}; optional; the driver keeps only issues in the flow's sibling set (questions.filter_affects)
                    "affects": _arr(_obj({"issue": _INT, "how": _TEXT})),
                    # adds_files: files this option adds to the asking worker's allowed list; optional. Only the fix
                    # stage grants them; the driver drops an option whose files it cannot add (questions.check_adds).
                    # An option may name one of the flow's own protected spec tests: the question is then the human's
                    # alone, and choosing the option lets the fixer edit that test
                    "adds_files": _arr(_TEXT),
                },
                required=["id", "label", "consequence"],
            ),
            2,
        ),
        "recommended": _TEXT,  # an option id
        "kind": {"type": "string", "enum": _KINDS},
        "reversible": _BOOL,  # can the choice be undone later
        "expert_views": _arr(_VIEW),
        "themes": _arr(_STR),  # short tags used to find earlier decisions on the same theme
        "risk": _STR,  # for kind "risk": what would no longer be protected or proven
        "outcome": _STR,  # what the human gets under the recommended option
        # Why the answer matters, in business terms: what changes for the human depending on the answer.
        "impact": _STR,
        "open_point": _STR,  # what is still unsettled after the rebuttal round
        # A fix worker asking what the human already answered in this flow says why: what changed or what is different.
        "asked_again_because": _STR,
        # Why the recommendation was made: which expert arguments, criticisms or replies decided it.
        "recommendation_reason": _obj(
            {
                "why_this": _TEXT,
                "relied_on": _arr(
                    _obj(
                        {"expert": _TEXT, "part": {"type": "string", "enum": ["argument", "criticism", "reply"]},
                         "option": _STR},
                        required=["expert", "part"],
                    ),
                    1,
                ),
                "accepted_costs": _arr(_STR),
                "dissent": _STR,
                "would_change_if": _TEXT,
            },
            required=["why_this", "relied_on", "would_change_if"],
        ),
        "panel": _BOOL,  # set by the driver; stripped from model output (plan._deliberate, plan._run_round)
        "must_ask": _BOOL,  # set by the driver: only the human answers this one; stripped from model output
        "from": _arr(_STR),  # ids of the experts' questions this question covers (plan synthesis)
        # set by the driver for a merged review card; stripped from model output
        "covers": _arr(_obj({"finding_id": _TEXT, "title": _STR, "lens": _STR}, required=["finding_id"])),
    },
    required=["id", "question", "context", "options", "recommended", "kind", "reversible"],
)
QUESTIONS: Schema = _arr(QUESTION)

_FINDING: Schema = _obj(
    {
        "id": _TEXT,
        "lens": _TEXT,  # the reviewer name
        "file": _STR,
        "line": _INT,
        "severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
        "title": _TEXT,
        "detail": _TEXT,
        "suggestion": _STR,
    },
    required=["id", "lens", "file", "severity", "title", "detail"],
)

_UNIT: Schema = _obj(
    {
        "id": _TEXT,
        "title": _TEXT,
        "files": _arr(_TEXT, 1),  # paths (relative to the repo root) the unit may create or change
        "steps": _arr(_TEXT, 1),
        "acceptance": _arr(_TEXT, 1),  # ids of acceptance criteria this unit satisfies
        "after": _arr(_STR),  # ids of units that must run first
    },
    required=["id", "title", "files", "steps", "acceptance"],
)

_PLAN: Schema = _obj(
    {
        "goal": _TEXT,
        "non_goals": _arr(_STR),
        "acceptance_criteria": _arr(_obj({"id": _TEXT, "text": _TEXT}), 1),
        "units": _arr(_UNIT, 1),
        "interfaces": _arr(_obj({"name": _TEXT, "signature": _TEXT, "file": _STR}, required=["name", "signature"])),
        # home: the owner suite the test belongs in once the work is done (repo-relative; it may not exist yet).
        # Required from the model; a stored plan written before it existed has none, and readers treat that as unknown.
        "test_spec": _arr(_obj({"id": _TEXT, "behaviour": _TEXT, "test_file": _TEXT, "home": _TEXT})),
        "untestable_reason": _STR,  # required non-empty when test_spec is empty
        "existing_test_edits": _arr(_obj({"file": _TEXT, "why": _TEXT})),
        # What the synthesis settled without asking, shown to the human as the Decided list. An expert
        # disagreement the synthesis settled belongs here too, with who disagreed in `disagreement`.
        "settled": _arr(_obj(
            {"question": _TEXT, "chosen": _TEXT,
             "basis": {"type": "string", "enum": ["detail", "fact", "principle", "merged", "dropped", "sibling"]},
             "evidence": _STR, "raised_by": _arr(_STR), "ids": _arr(_STR), "disagreement": _STR},
            required=["question", "chosen", "basis"])),
        # Things the human may want to look at that are not decisions: risks carried, weak spots, doubts.
        "worth_a_look": _arr(_obj({"item": _TEXT, "raised_by": _arr(_STR), "why": _STR}, required=["item"])),
    },
    required=["goal", "acceptance_criteria", "units", "test_spec"],
)

# Something an expert found that the ticket does not ask for. The synthesis never decides these: a same-bug
# sibling is fixed in the same change and reported; anything wider becomes a card (fix here, file it, leave it).
BEYOND_OPTIONS = ("fix_here", "file_it", "leave_it")
_BEYOND: Schema = _obj(
    {
        "id": _TEXT,
        "finding": _TEXT,  # what was found, in one or two plain sentences
        "where": _STR,  # the file, module or behaviour
        "raised_by": _arr(_STR),
        "same_bug_sibling": _BOOL,  # the same bug as the ticket's, in a sibling place
        "recommended": {"type": "string", "enum": list(BEYOND_OPTIONS)},
        "reason": _STR,  # why that option is recommended
        "fix_cost": _STR,  # what fixing it in this ticket adds: files, risk, size
        "leave_risk": _STR,  # what stays broken or exposed if it is left
        "issue_title": _STR,  # the follow-up issue the driver files under file_it
        "issue_body": _STR,
    },
    required=["id", "finding", "same_bug_sibling", "recommended"],
)

# The selector states what the ticket puts at stake before it seats anyone, so the panel's size follows the stakes.
# Named `stakes`, not `impact`: a question card's `impact` is a different field (why the decision matters).
PLAN_SELECTOR: Schema = _obj(
    {
        "stakes": _obj(
            {"summary": _TEXT, "what_breaks": _STR, "who_sees": _STR, "reversibility": _STR,
             "level": {"type": "string", "enum": ["low", "medium", "high"]}},
            required=["summary", "level"]),
        "experts": _arr(_obj({"name": _TEXT, "why": _STR}, required=["name"]), 1),
    },
    required=["stakes", "experts"],
)

PLAN_EXPERT: Schema = _obj(
    {
        "advice": _arr(_TEXT),
        "risks": _arr(_STR),
        "questions": QUESTIONS,
        # What the expert found that the ticket does not ask for. Reported, never decided, by the expert.
        "beyond_ticket": _arr(_obj({"finding": _TEXT, "where": _STR, "same_bug_sibling": _BOOL, "why": _STR},
                                   required=["finding"])),
    },
    required=["advice"],
)

# Synthesis returns either questions to settle first, or the plan.
PLAN_SYNTHESIS: Schema = _obj(
    {
        "status": {"type": "string", "enum": ["needs_answers", "done"]},
        "questions": QUESTIONS,
        "plan": _PLAN,
        "beyond_ticket": _arr(_BEYOND),
    },
    required=["status"],
)

# A proposed split of an oversized plan into linked tickets (#944; returned by the plan_split call).
# `units` holds plan unit ids (the plan's `_UNIT.id`); `after` holds indexes of earlier tickets in this list.
# scripts/flow3/plan_split.validate_split checks what the schema cannot (coverage, order, size).
PLAN_SPLIT: Schema = _obj(
    {
        # `tests`: the plan's test_spec ids this ticket proves (optional, so saved proposals made before it still load).
        "tickets": _arr(_obj({"title": _TEXT, "summary": _STR, "units": _arr(_TEXT, 1), "after": _arr(_INT),
                              "tests": _arr(_TEXT)},
                             required=["title", "summary", "units", "after"]), 2),
        "why": _STR,
    },
)

# The readiness check on composed split tickets (plan_split_ready): one gap per ticket a human must fill.
# `ticket` is the 0-based index in the list the check was given; `question` is the standard plan question card.
PLAN_SPLIT_READY: Schema = _obj(
    {
        "gaps": _arr(_obj({"ticket": _INT, "question": QUESTION})),
    },
    required=["gaps"],
)

# The rebuttal round: each expert's position after reading the others' views on one question.
# The model's `stance` is advisory. The driver derives the stored hold/moved from the favoured option
# (plan.panel_views), so the model's word is not read for the card.
PLAN_REBUTTAL: Schema = _obj(
    {
        "positions": _arr(
            _obj(
                {
                    "question_id": _TEXT,
                    "stance": _STR,  # advisory only: any word is accepted, the driver derives hold/moved
                    "favours": _TEXT,
                    "argument": _TEXT,
                    "criticisms": _arr(_CRITICISM, 1),
                    "reply_to_strongest": _TEXT,
                    "open_point": _STR,
                },
                required=["question_id", "stance", "favours", "argument", "criticisms", "reply_to_strongest"],
            ),
            1,
        )
    },
    required=["positions"],
)

# The review rebuttal round: one expert's position on each split review question after reading the others.
# `favours` may be '' to withdraw (then `why` says why). `criticisms` may be empty only when withdrawing;
# the driver checks that and the options (questions.py), so the schema only sets the shape.
REVIEW_REBUTTAL: Schema = _obj(
    {
        "positions": _arr(
            _obj(
                {
                    "question_id": _TEXT,
                    "favours": _STR,
                    "why": _TEXT,
                    "criticisms": _arr(_CRITICISM),
                    "reply": _STR,
                },
                required=["question_id", "favours", "why", "criticisms"],
            ),
            1,
        )
    },
    required=["positions"],
)

# The stance pass: one expert's stance on every open question, given in isolation. No `stance`,
# `reply_to_strongest` or `panel`: the driver derives those. `needs_human` is optional and, when present,
# carries a non-empty reason.
PANEL_STANCES: Schema = _obj(
    {
        "stances": _arr(
            _obj(
                {
                    "question_id": _TEXT,
                    "favours": _TEXT,
                    "why": _TEXT,
                    "criticisms": _arr(_CRITICISM),
                    "needs_human": _obj({"reason": _TEXT}, required=["reason"]),
                },
                required=["question_id", "favours", "why", "criticisms"],
            ),
            1,
        )
    },
    required=["stances"],
)

PLAN_AUDIT: Schema = _obj(
    {
        "verdict": {"type": "string", "enum": ["pass", "gaps"]},
        "gaps": _arr(_obj({"text": _TEXT, "kind": {"type": "string", "enum": ["plan_gap", "unasked_question"]}})),
        "questions": QUESTIONS,  # one per gap of kind unasked_question
    },
    required=["verdict"],
)

# A call that edits files reports what it believes it did. The driver reads git for the facts.
WORK: Schema = _obj(
    {
        "status": {"type": "string", "enum": ["done", "partial", "needs_answers", "blocked"]},
        "summary": _TEXT,
        # When blocked: the worker cannot finish from where it is, and more turns or a stronger model
        # would not help. `needs` is the kind of thing required; `what` names it (the command, the file).
        # When blocked is absent: status is not "blocked", and the blocked object is not needed.
        "blocked": _obj({"reason": _TEXT, "needs": {"type": "string", "enum": list(BLOCKED_NEEDS)}, "what": _STR},
                        required=["reason", "needs"]),
        "remaining": _arr(_STR),  # what is left, when partial
        "elsewhere": _arr(_STR),  # changes needed in files the worker may not edit; passed to later units
        "questions": QUESTIONS,
    },
    required=["status", "summary"],
)
# The test author's output is WORK plus an optional `over_budget_reason`: what the test budget made it leave out, and why.
TEST_AUTHOR: Schema = {**WORK, "properties": {**WORK["properties"], "over_budget_reason": _STR}}
IMPLEMENTER: Schema = WORK
FIXER: Schema = WORK
CONFLICT_RESOLVER: Schema = WORK

# Why a spec test is still red (PLAN.md section 7.4).
JUDGE: Schema = _obj(
    {
        "verdict": {"type": "string", "enum": ["code_wrong", "test_wrong", "spec_wrong", "tests_cannot_run"]},
        "reason": _TEXT,
        "edit_weakens": _BOOL,  # for test_wrong: would the correcting edit weaken or remove an assertion
        "test_edit": _STR,  # for test_wrong and spec_wrong: what to change in the test, in words
        # The short card text, used only when the verdict goes to the human (spec_wrong, or a weakening test_wrong).
        "question": _STR,  # one sentence: the behaviour the person is choosing
        "summary": _STR,  # two or three plain sentences: why the person is being asked
        "change_does": _STR,  # one or two sentences: what choosing "Change the test" leads to
        "keep_does": _STR,  # one or two sentences: what choosing "Keep the test as it is" leads to
        "recommend": {"type": "string", "enum": ["apply", "keep"]},
        "test_files": _arr(_STR),  # the spec test files the verdict is about; empty or absent means all of them
    },
    required=["verdict", "reason"],
)

# What a human's answer that names no file says about editing each spec test. Unsure must be "unclear".
APPROVAL_READER: Schema = _obj(
    {
        "files": _arr(
            _obj(
                {
                    "file": _TEXT,
                    "verdict": {"type": "string", "enum": ["approved", "not_approved", "unclear"]},
                    "change": _STR,
                },
                required=["file", "verdict"],
            )
        ),
    },
    required=["files"],
)

# Compare a spec test edit with what the human approved. Unsure must be "beyond_approval".
APPROVAL_JUDGE: Schema = _obj(
    {
        "verdict": {"type": "string", "enum": ["within_approval", "beyond_approval"]},
        "no_longer_proven": _STR,
    },
    required=["verdict"],
)

# Classify each change to an existing test (PLAN.md section 12). Unsure must be "weakens".
EDIT_JUDGE: Schema = _obj(
    {
        "edits": _arr(
            _obj(
                {
                    "file": _TEXT,
                    "verdict": {"type": "string", "enum": ["keeps_or_tightens", "weakens"]},
                    "reason": _TEXT,
                    "no_longer_proven": _STR,
                    "what_changed": _STR,
                    "ticket_view": _STR,
                    "recommend": {"type": "string", "enum": ["apply", "keep"]},
                },
                required=["file", "verdict", "reason"],
            )
        )
    }
)

REVIEW_SCOUT: Schema = _obj(
    {
        "lenses": _arr(
            _obj({"lens": _TEXT, "candidates": _arr(_obj({"file": _STR, "line": _INT, "note": _TEXT}, required=["note"]))}),
            1,
        )
    }
)

# Optional on every reviewer: its doubt about an answer in the person's own words, asked as a card before triage.
_REVIEWER_ASKS: Dict[str, Schema] = {
    "status": {"type": "string", "enum": ["done", "needs_answers"]}, "questions": QUESTIONS}
REVIEWER: Schema = _obj({"findings": _arr(_FINDING), **_REVIEWER_ASKS}, required=["findings"])

# Contrarian Carl reads the other reviewers' findings: his own findings, and the ones he disputes.
REVIEW_CARL: Schema = _obj(
    {
        "findings": _arr(_FINDING),
        "challenges": _arr(_obj({"finding_id": _TEXT, "why": _TEXT}, required=["finding_id", "why"])),
        **_REVIEWER_ASKS,
    },
    required=["findings"],
)

DEFER_KINDS = ("beyond_ticket", "non_goal", "not_worth_it")
DEFER_OPTIONS = ("fix", "file_start", "file_blocked", "file_it", "leave")

VERIFIER: Schema = _obj(
    {
        "verdicts": _arr(
            _obj(
                {
                    "finding_id": _TEXT,
                    "verdict": {"type": "string", "enum": ["confirmed", "refuted", "needs_measurement"]},
                    "evidence": _TEXT,
                    "command": _STR,  # for needs_measurement: a command that would settle it
                },
                required=["finding_id", "verdict", "evidence"],
            )
        )
    }
)

# Optional on doing_it, needs_you and deferred items: what the finding is to the ticket, and whether its fix widens
# behaviour. The driver routes fix versus file from them (steps/review_route.py); an item without `scope` is
# handled as before.
TRIAGE_SCOPES = ("own_change", "required", "beyond")
_ROUTE_FIELDS: Dict[str, Schema] = {"scope": {"type": "string", "enum": list(TRIAGE_SCOPES)}, "widens": _BOOL}

# Optional on needs_you and deferred items (#1117): the basis for the recommended option of a low/nit question, cited
# only when it follows from a human's earlier answer, a project rule or a pattern already in the code. The driver
# verifies it (stakes.verify_basis) before settling the question without the human; a basis that does not check
# out, or none, means the question is asked. Shapes: docs/v3/INTERFACES.md "Low-stakes basis".
BASIS_TYPES = ("human_answer", "project_rule", "code_pattern")
BASIS: Schema = _obj({"type": {"type": "string", "enum": list(BASIS_TYPES)}, "ref": _STR, "quote": _STR,
                      "files": _arr(_STR)}, required=["type"])

TRIAGE: Schema = _obj(
    {
        "doing_it": _arr(_obj({"finding_id": _TEXT, "fix": _TEXT, "files": _arr(_STR), **_ROUTE_FIELDS},
                              required=["finding_id", "fix"])),
        "needs_you": _arr(_obj({"finding_id": _TEXT, "question": QUESTION, "basis": BASIS, **_ROUTE_FIELDS},
                               required=["finding_id", "question"])),
        "needs_measurement": _arr(
            _obj(
                {"finding_id": _TEXT, "command": _TEXT, "read_only": _BOOL, "confirms_if": _TEXT},
                required=["finding_id", "command", "read_only", "confirms_if"],
            )
        ),
        "deferred": _arr(_obj({
            "finding_id": _TEXT, "reason": _TEXT,
            "kind": {"type": "string", "enum": list(DEFER_KINDS)}, "non_goal": _STR,
            "recommended": {"type": "string", "enum": list(DEFER_OPTIONS)},
            "recommended_why": _STR, "fix_cost": _STR, "leave_risk": _STR,
            "issue_title": _STR, "issue_body": _STR, "basis": BASIS, **_ROUTE_FIELDS,
        }, required=["finding_id", "reason"])),
        "gut_check": _STR,
    },
    required=["doing_it", "needs_you", "needs_measurement", "deferred"],
)

# `regressions` is asked for only after the last review round (no review reads that fix): defects the fix
# itself introduced. Optional, so a verifier that was not asked may leave it out.
FIX_VERIFY: Schema = _obj(
    {"results": _arr(_obj({"finding_id": _TEXT, "addressed": _BOOL, "evidence": _TEXT})),
     "regressions": _arr(_FINDING)},
    required=["results"],
)

# A later review round's one reviewer (#1117): it reads only the fix delta and returns new findings in the
# reviewers' shape, so dedupe, the verifier and triage read them unchanged. Whether each fix landed is the
# fix verifier's ruling, stored in data.fix (the owner chose not to show the reviewer the targeted findings).
# A fix-review finding also says whether it is a security defect, so a later round keeps the security signal (#1117).
# Optional like `line` and `suggestion` (the finding schema lists its required keys); the prompt asks for it always.
_FIX_REVIEW_FINDING: Schema = _obj(
    dict(_FINDING["properties"], security=_BOOL),
    required=list(_FINDING["required"]),
)
FIX_REVIEW: Schema = _obj({"findings": _arr(_FIX_REVIEW_FINDING), **_REVIEWER_ASKS}, required=["findings"])

FACT_SCOUT: Schema = _obj(
    {
        "answers": _arr(
            _obj(
                {
                    "question_id": _TEXT,
                    "found": _BOOL,  # false when it could not be checked; the question then goes on
                    "option_id": _STR,
                    "answer": _STR,
                    "evidence": _STR,
                    # Where an answer came from. Required whenever found is true: a found answer with no
                    # source, or an unknown one, is treated as unverified and is not settled (questions.py).
                    "source": {"type": "string", "enum": ["repo", "ticket_body", "comment", "plan"],
                               "description": "Required when found is true."},
                    "quote": _STR,
                },
                required=["question_id", "found"],
            )
        )
    }
)

# A draft for a fact question nobody has answered: one entry per part the question asks for (PLAN.md section 6).
# One North Star lens scout's sweep (north_star.py). The lens is not a model field: the driver assigns it.
# `says` is a verbatim quote for adrs and docs and a paraphrase for in-flight; `where` is a path:line or '#<number>'.
NORTH_STAR_SCOUT: Schema = _obj(
    {
        "sources_read": _arr(_STR),
        "unreadable": _arr(_STR),
        "related": _arr(
            _obj(
                {"id": _TEXT, "where": _STR, "says": _STR, "touches": _STR},
                required=["id"],
            )
        ),
    },
    required=["sources_read", "unreadable", "related"],
)

PROPOSER: Schema = _obj(
    {
        "question_id": _TEXT,
        "parts": _arr(
            _obj(
                {
                    "name": _TEXT,
                    "value": _TEXT,
                    "source": {"type": "string", "enum": ["ticket", "plan", "repo_convention", "invented"]},
                    "where": _STR,  # file:line for repo_convention
                    "is_guess": _BOOL,
                    # The exact passage for a ticket or plan part. Checked against the source; unverified
                    # parts are downgraded to invented.
                    "quote": _STR,
                },
                required=["name", "value", "source"],
            )
        ),
        "guesses": _arr(_STR),
    },
    required=["question_id", "parts"],
)

# One entry per question. "decides" answers it; "revisit" means a principle applies but this case looks
# like its "Revisit if"; "none" means no principle decides it.
# What a question the driver settles itself is about (questions.py, "bookkeeping").
DRIVER_KINDS = ("ownership", "ordering", "tooling", "fact")

# Does an earlier ruling in this epic already decide a question (docs/tower/USING.md "Epic groups")?
EPIC_MATCHER: Schema = _obj(
    {
        "ruling_id": _STR,  # the ruling that decides it, or "" when none does
        "option_id": _STR,  # the option of THIS question that the ruling selects
        "confidence": {"type": "string", "enum": ["high", "low", "none"]},
        "reason": _STR,
    },
    # ruling_id and option_id are both required; both are empty strings when confidence is "none".
    required=["ruling_id", "option_id", "confidence"],
)

# Proposes review cards that one answer settles together (review_merge.py). A group names finding ids that
# describe the same underlying gap; no groups (the fake provider's default) means no merge.
CARD_MATCHER: Schema = _obj(
    {
        "groups": _arr(
            _obj(
                {"finding_ids": _arr(_TEXT, 2), "same_because": _STR},
                required=["finding_ids"],
            )
        ),
    },
    required=["groups"],
)

# Which open issue, if any, already tracks a review finding (review_route.judge_borderline, #1210). `issue` is one of
# the numbers offered, or 0 when none is the same problem.
DUP_JUDGE: Schema = _obj({"issue": _INT, "reason": _STR}, required=["issue"])

PRINCIPLE_RESOLVER: Schema = _obj(
    {
        "results": _arr(
            _obj(
                {
                    "question_id": _TEXT,
                    "outcome": {"type": "string", "enum": ["decides", "revisit", "none"]},
                    "principle_id": _STR,
                    "option_id": _STR,
                    "reason": _STR,
                    # Who can settle it: a person, or the driver from its own rules (questions.py).
                    "who": {"type": "string", "enum": ["human", "driver"]},
                    "driver_kind": {"type": "string", "enum": list(DRIVER_KINDS)},
                },
                required=["question_id", "outcome"],
            )
        )
    }
)

# Interpret a free-text or dictated reply against the open cards (PLAN.md section 6).
VOICE: Schema = _obj(
    {
        "answers": _arr(
            _obj(
                {
                    "question_id": _TEXT,
                    "option_id": _STR,
                    "answer": _TEXT,
                    "reason_quote": _STR,  # the human's own words
                    "confidence": {"type": "string", "enum": ["high", "low"]},
                },
                required=["question_id", "answer", "confidence"],
            )
        ),
        "directions": _arr(_obj({"text": _TEXT, "quote": _STR}, required=["text"])),
        "unplaced": _arr(_STR),  # things said that could not be placed, or contradictions
        # Words about a card that are not an answer: new context, a concern, or a request to think again (#1359).
        "feedback": _arr(_obj({"question_id": _TEXT, "text": _TEXT}, required=["question_id", "text"])),
    },
    required=["answers", "directions"],
)

# One open question put again after the human gave feedback on it (#1359): the whole new question, and what changed.
REPOSE: Schema = _obj(
    {
        "question": QUESTION,
        "what_changed": _TEXT,  # one or two plain sentences: what the feedback changed in the question
    },
    required=["question", "what_changed"],
)

# Whether words typed on a card can be acted on (questions._can_act_on).
REPLY_TRIAGE: Schema = _obj({"proceed": _BOOL}, required=["proceed"])

# One typed answer read against its card (questions.read_free_text). `option_id` is one of the card's option ids, or ""
# when the words name none. `clear` says the decision and the path are both plain from the words; `pivot` is set when
# they change scope beyond the card. `directions` are instructions the words also give, beside the answer.
READ_FREE_TEXT: Schema = _obj(
    {
        "option_id": _STR,
        "instruction": _STR,  # the path in plain words, as the flow will carry it out
        "clear": _BOOL,
        "heard": _STR,  # what the reader understood the person to say
        "plan_instead": _STR,  # what the flow will do instead, in plain words
        "pivot": _STR,
        "directions": _arr(_STR),
    },
    required=["option_id", "instruction", "clear", "heard", "plan_instead", "pivot", "directions"],
)

FINDING_SUMMARY = _obj({"problems": _arr(_obj({"headline": _TEXT, "points": _arr(_TEXT, 1),
                                               "finding_ids": _arr(_TEXT, 1)}), 1)})

PR_TEXT: Schema = _obj({"title": _TEXT, "body": _TEXT})

# Proposed principles from the decision log.
PRINCIPLE_SUGGEST: Schema = _obj(
    {
        "proposals": _arr(
            _obj(
                {"id": _TEXT, "title": _TEXT, "statement": _TEXT, "spirit": _TEXT, "revisit_if": _TEXT,
                 "from_decisions": _arr(_STR)}
            )
        )
    }
)

# Whether a ticket asks flow3 to build something (suitability.py). The model says only the kind, a reason and the
# human steps; the driver derives the verdict. "build" comes first so the fake model's default answer is fit.
SUITABILITY: Schema = _obj(
    {
        "ticket_kind": {"type": "string",
                        "enum": ["build", "experiment", "investigation", "human_action", "mixed", "unsure"]},
        "reason": _STR,
        # A human step: do (what the person does), bring_back (what they return with, '' when nothing), when (the gate).
        "steps": _arr(_obj({"do": _TEXT, "bring_back": _STR,
                            "when": {"type": "string", "enum": ["before_build", "before_merge"]}},
                           required=["do", "bring_back", "when"])),
    },
    required=["ticket_kind", "reason", "steps"],
)

# The kinds a stop card may offer: the keys of stop_actions.KINDS, which imports this module's importers
# (stop_card asserts that the two agree).
STOP_ACTION_KINDS = ("recheck", "resume", "resume_note", "raise_budget", "abandon", "claude_prompt")

# The card for a stop nobody planned for (stop_card.py). Python fills in every label.
STOP_CARD: Schema = _obj(
    {
        "headline": _TEXT,
        "why_blocked": _TEXT,
        "why_matters": _TEXT,
        "decision": _TEXT,
        "options": _arr(_obj({"kind": {"type": "string", "enum": list(STOP_ACTION_KINDS)}, "effect": _TEXT}),
                        min_items=2),
        "recommended_kind": {"type": "string", "enum": list(STOP_ACTION_KINDS)},
        "recommended_why": _TEXT,
        "suggestion": _STR,
    },
    required=["headline", "why_blocked", "why_matters", "decision", "options", "recommended_kind", "recommended_why"],
)

BY_ROLE: Dict[str, Schema] = {
    "plan_selector": PLAN_SELECTOR,
    "plan_expert": PLAN_EXPERT,
    "plan_carl": PLAN_EXPERT,
    "plan_synthesis": PLAN_SYNTHESIS,
    "plan_split": PLAN_SPLIT,
    "plan_split_ready": PLAN_SPLIT_READY,
    "plan_auditor": PLAN_AUDIT,
    "plan_rebuttal": PLAN_REBUTTAL,
    "plan_stances": PANEL_STANCES,
    "review_stances": PANEL_STANCES,
    "review_rebuttal": REVIEW_REBUTTAL,
    "test_author": TEST_AUTHOR,
    "implementer": IMPLEMENTER,
    "fixer": FIXER,
    "conflict_resolver": CONFLICT_RESOLVER,
    "judge": JUDGE,
    "edit_judge": EDIT_JUDGE,
    "approval_reader": APPROVAL_READER,
    "approval_judge": APPROVAL_JUDGE,
    "review_scout": REVIEW_SCOUT,
    "reviewer": REVIEWER,
    "reviewer_mech": REVIEWER,
    "review_carl": REVIEW_CARL,
    "verifier": VERIFIER,
    "triage": TRIAGE,
    "fix_verify": FIX_VERIFY,
    "fix_review": FIX_REVIEW,
    "fact_scout": FACT_SCOUT,
    "north_star_scout": NORTH_STAR_SCOUT,
    "proposer": PROPOSER,
    "resolver": PRINCIPLE_RESOLVER,
    "epic_matcher": EPIC_MATCHER,
    "suitability": SUITABILITY,
    "stop_card": STOP_CARD,
    "card_matcher": CARD_MATCHER,
    "dup_judge": DUP_JUDGE,
    "voice": VOICE,
    "reposer": REPOSE,
    "free_text_reader": READ_FREE_TEXT,
    "reply_triage": REPLY_TRIAGE,
    "pr_text": PR_TEXT,
    "finding_summary": FINDING_SUMMARY,
}


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def validate(instance: Any, schema: Schema, path: str = "$") -> List[str]:
    """Errors (empty when valid) for instance against the schema subset this module uses."""
    errors: List[str] = []
    expected = schema.get("type")
    if isinstance(expected, str) and not _type_ok(instance, expected):
        return [f"{path}: expected {expected}, got {type(instance).__name__}"]
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} is not one of {schema['enum']}")
    if isinstance(instance, str) and len(instance) < int(schema.get("minLength", 0)):
        errors.append(f"{path}: string is shorter than {schema['minLength']}")
    if isinstance(instance, list):
        if len(instance) < int(schema.get("minItems", 0)):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(instance):
                errors.extend(validate(item, items, f"{path}[{index}]"))
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in instance:
                errors.append(f"{path}: missing required property {name!r}")
        for name, value in instance.items():
            if name in props:
                errors.extend(validate(value, props[name], f"{path}.{name}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected property {name!r}")
    return errors
