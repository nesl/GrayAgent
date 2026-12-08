# AH1: Agent-Refined Human Strategy (AH in the chapter)

AH1 is the revision of HS1 by an LLM agent (Claude Code) that kept every human sentence and added guidance, using
training and development data only; it was frozen before evaluation.

Starting point: `strategies/human/HS1.txt` (5 rules, unchanged on disk).
Evidence: a critique of HS1 (not shipped) built from the training questions (`train_manifest.json`, native Qwen3.6
traces) and the development inputs (`dev_manifest.json`, native Qwen3.6 traces with three seeds, and a short HS1 trial run) only. No test data, no other method's
strategy text (`strategies/L/`, `strategies/TQP/`) was read. No model was run.

Mapping of rules: human 1 -> rev 1; human 2 -> rev 2; human 3 -> rev 4; human 4 -> rev 6; human 5 -> rev 8.
New rules 3, 5, 7 are inserted next to the human rule they extend; human order is preserved.

Labels: [H] human original verbatim; [H→AI] human sentence edited; [AI] new sentence. Critique point = numbered item in
"Critique of the human draft".

| Rule | Sentence | Label | Justification |
|---|---|---|---|
| 1 | Based on the question, first try to determine how many vehicles are involved. | [H] | — |
| 2 | Based on the question, check whether the sensors at the location relevant to solving the question have all been queried. | [H] | — |
| 2 | If not, prioritize querying sensors at that location. | [H] | — |
| 2 | Also consider sensors where an involved vehicle's possible routes split. | [AI] | Critique 1: only 42/123 minimal-set sensors are at named junctions; the rest lie on route splits (cases 3, 7). |
| 3 | Choose sensors by what their log can settle, not by type. | [AI] | Critique 1: 70 % of queries plate cameras vs 18 % in minimal sets. |
| 3 | An anonymous log (event, presence, radar, appearance) at the right junction is often enough, since the closed world and speed limits restrict which vehicle made each record. | [AI] | Critique 1: successes 6, 7, 11 used anonymous logs; E+P+R+A = 82 % of minimal-set sensors. |
| 3 | Do not sweep plate cameras far from the vehicles' reachable routes. | [AI] | Critique 1: 32/107 TRAIN and 84/324 dev plate queries empty; cases 2, 3, 8 (case 8 under the human strategy). |
| 4 | If there is uncertainty, explicitly list the uncertainties and identify which sensors could be queried to resolve them. | [H] | — |
| 4 | If there is no remaining uncertainty, then answer the question. | [H] | — |
| 4 | Answer without querying only if the records you hold already rule out every alternative. | [AI] | Critique 2: 28/66 TRAIN zero-query answers, ES 0/28 (case 1); zero-query is fine only when held logs suffice (dev class A, ES 19/19). |
| 5 | A complete log without a matching record proves no passage there in that window. | [AI] | Critique 3: cases 4, 5, 10 had sufficient evidence (ES 1) but failed EC by ignoring empty complete logs. |
| 5 | A junction whose log you do not hold proves nothing; never treat "not observed" as "did not happen". | [AI] | Critique 3: cases 3, 8, 9 (case 9 under the human strategy: "we lack evidence of loops, the answer is 1"). |
| 6 | If multiple vehicles are involved, try to determine the possible trajectory of each vehicle. | [H] | — |
| 6 | If some sensor observations cannot be reliably assigned to a specific vehicle, carefully consider whether the evidence supports a unique answer or only a set of possible answers. | [H] | — |
| 7 | Before submitting, test every allowed value, including ties, simultaneity and the event not happening: keep it if some world consistent with all records produces it, drop it if records exclude it. | [AI] | Critique 4: 11 TRAIN / 16 dev under-claims dropping simultaneous / tie / not_both; 5 dev over-claims (case 10). |
| 7 | For time ranges, take the extremes over all feasible routes and speeds. | [AI] | Critique 4: range bounds too narrow in TRAIN DU/RT items (case 2: max 54.0 vs 57.3). |
| 8 | For complex questions involving multiple times, multiple time intervals, multiple locations, or similar components, first identify and extract those components, formulate the problem as an explicit multi-step task, and solve it step by step. | [H] | — |

Counts: 10 [H] sentences (all human sentences kept verbatim), 0 [H→AI], 8 [AI]. Length 293 words (excluding rule numbers).
Frozen 2026-11-25 02:26 PST before any HS1/AH1 test result was inspected; never edited after.
