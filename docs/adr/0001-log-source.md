# ADR 0001: Synthetic log generator with labeled incidents, plus file upload for real logs

**Status:** Accepted

## Context
We need logs to detect anomalies in, and we need to prove the detection works. Real production logs are not available, and real logs come without labels, so accuracy cannot be measured on them.

## Decision
Build a synthetic log generator for 5 services with a daily traffic pattern and mild noise. It injects labeled incidents (`error_spike`, `gradual_degradation`, `deploy_regression`, `dependency_timeout`, `new_exception_signature`) and benign noise that must not alert (isolated error blips, a traffic surge with an unchanged error ratio). Every incident is written to a ground-truth file. A fixed seed makes it deterministic.

Real logs are supported through `POST /api/v1/logs/upload` in JSON-lines or plain-text format.

## Alternatives
- **Public log datasets (for example Loghub):** realistic, but labels are sparse or missing, and format variety costs time.
- **Real logs only:** no ground truth, so no evaluation.

## Consequences
- Precision, recall and detection delay can be measured and reproduced.
- Synthetic data is cleaner than real data. The eval report must say so.
- The upload endpoint shows the parsers work on real files.
