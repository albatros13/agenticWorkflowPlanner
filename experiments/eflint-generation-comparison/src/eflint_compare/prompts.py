import json

from .models import Case, GeneratedSpec, Method

COMMON = """You formalise the supplied synthetic policy as eFLINT declarations.
Preserve the supplied vocabulary, parameter order and atomic domains exactly. You may add
helper facts if needed. Model every rule and exception; do not invent extra conditions.
Return declarations only. Do not generate instances, initial state, scenarios, queries,
imports, source quotations or explanatory prose. The harness supplies state and tests.

Supported language shared by both methods:
- Fact NAME Identified by String/Int, finite literal values, or component types joined by *.
- Fact conditions use Holds when; duty conditions use Violated when.
- Duties have Holder, Claimant, and optional Related to parameters.
- Acts have Actor, optional Recipient and Related to, optional Holds when, Creates and Terminates.
- Act parameter order is actor, recipient, related_to. Duty order is holder, claimant, related_to.
- Variables use parameter type names. Suffix repeated types with 2, 3, etc.
- Expressions: &&, ||, !, parentheses, ==, !=, <, <=, >, >=, True, False,
  Holds(term), Enabled(term), Violated(term), (Exists x : expression), (Forall x : expression).
- Terms use explicit arguments or f() for the same-named parameters in scope.
- Strings must be quoted or capitalised literals. Finite domains are comma separated.
- Do not put Holds when on open String/Int atomic types. No Conditioned by or other extensions.
- Each eFLINT declaration ends with a period. Creates/Terminates each take a single term;
  repeat the clause for multiple effects. Related to uses comma-separated type names.
"""


def system_prompt(method: Method) -> str:
    if method == "direct":
        return COMMON + "\nReturn only raw eFLINT source, without Markdown fences.\n"
    return COMMON + """
Return only JSON matching the supplied schema (or the emit_spec tool input).
The JSON stores declarations as fields; expressions and terms remain eFLINT strings.
Use null for absent conditions/recipient, [] for absent lists. Field values must omit
clause keywords and trailing periods. Do not use Markdown fences.
"""


def draft_prompt(case: Case, method: Method, *, json_mode: str) -> str:
    prompt = f"POLICY: {case.title}\n{case.text}\n\nVOCABULARY CONTRACT:\n{case.vocabulary}\n"
    if case.required_signatures:
        prompt += "\nREQUIRED DECLARATION SIGNATURES (no rule conditions supplied):\n" + json.dumps(case.model_dump(mode="json")["required_signatures"])
    if method == "json" and json_mode == "text":
        prompt += "\nJSON SCHEMA:\n" + json.dumps(GeneratedSpec.model_json_schema())
    return prompt


def repair_prompt(original: str, response: str, errors: list[str]) -> str:
    return (original + "\n\nPREVIOUS OUTPUT:\n" + response +
            "\n\nVALIDATION FEEDBACK (development checks only):\n" +
            "\n".join(f"- {e}" for e in errors[:40]) +
            "\n\nReturn the complete corrected specification in the same output format.\n")
