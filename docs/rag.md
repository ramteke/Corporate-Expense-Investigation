# Policy retrieval and evidence qualification

The expense app uses SQLite FTS5 for lexical policy search and filters the result by expense category and expense date. It does not use embeddings or a vector database.

The retrieval result contains one of three statuses:

- **SUFFICIENT:** an effective clause was found and applicable clauses do not disagree on reimbursement terms.
- **INSUFFICIENT_EVIDENCE:** no effective clause applies to the submitted category/date.
- **CONTRADICTORY:** multiple effective clauses overlap and disagree on cap, currency, cap unit, reimbursability or evidence requirements.

If text search has no match but a category/date policy exists, retrieval uses the applicable clause as a deterministic fallback. An insufficient or contradictory status prevents the rules from producing a recommendation.

The model is not asked to invent missing policy content or decide reimbursement amounts. This version does not generate a policy explanation with model citations. Results include clause identifiers, policy version, effective dates and text so a reviewer can inspect the retrieved source. Semantic correctness still depends on the policy records and rule engine.

The default policy rows are synthetic examples. They are not a company policy system of record.
