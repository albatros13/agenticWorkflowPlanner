# petriflow_generator — private storage

- `runs/<run_id>/` — one folder per model: `model.xml` (Petriflow) and `response.json` (summary,
  validation, origin). `run_id` is returned as `petriflow_ref` / `artifacts_ref`.

`PETRIFLOW_RUNS_DIR` overrides the location. Contents are runtime data and **gitignored**; only this
README is tracked.
