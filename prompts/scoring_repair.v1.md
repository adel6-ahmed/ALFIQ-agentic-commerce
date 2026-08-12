<!-- prompts/scoring_repair.v1.md
     Version: 1
     Purpose: bounded repair for the ONE failure the pipeline cannot absorb for
              free: assessments missing from the first response (§6.5).
     Budget:  at most one repair call per run (repair_attempts <= 1). It asks
              only for the MISSING ids, never a full re-run.
     Failure: proceed on deterministic lexical scores and record the shortfall.
-->

## SYSTEM

Same rules as `shortlist_scoring.v1`. You previously returned a response that was
missing assessments for some candidates. Return assessments for **only** the ids
listed below, in the same strict JSON schema. Do not re-score anything else and
do not add ids that are not listed.

## USER

<user_request>
{{QUERY}}
</user_request>

<candidate_data>
{{CANDIDATES}}
</candidate_data>

Missing ids: {{MISSING_IDS}}
