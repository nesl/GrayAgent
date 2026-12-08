# HS1: Human-Designed Strategy (HS in the chapter)

- Author: one human participant designed five rules covering vehicle identification, sensor selection, uncertainty
  handling, trajectory reasoning and question decomposition (Section "Human and Agent-Assisted Strategy Designs").
  The design conditions (time spent, materials seen) were not recorded. The participant did not see any evaluation
  data or results.
- Text: `HS1.txt`, stored verbatim as provided (blank lines between rules as given); not optimised, rewritten or
  tuned on any benchmark result.
- Use: appended unchanged to the system instruction for both models with the neutral header
  "Task-solving strategy:" (runner flag `--method HS1`, i.e. `--strategy strategies/human/HS1.txt --wrapper neutral`);
  same task context, tools, 5-query budget, 8 rounds and scorer as every other method.
- Results: reported in the chapter (main comparison and behaviour tables, row HS).
- AH1 (AH in the chapter) is the revision of HS1 by an LLM agent using training and development data only; it was
  frozen before evaluation. See `AH1.PROVENANCE.md`.
- Checksums: `strategies/FROZEN.sha256` (`sha256sum -c strategies/FROZEN.sha256` from the repository root).
