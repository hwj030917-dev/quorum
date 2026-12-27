# Quorum benchmark — multi-agent board vs single-prompt baseline

Generated 2026-12-27T20:29:51+0900 · worker model `gemma-4-31b-it` · judge model `qwen3.5-397b` · 4 synthetic tenders / 13 bid documents / 57 mandatory gates.

## Aggregate

| Metric | Quorum board | Single-prompt baseline |
|---|---|---|
| Mandatory gate accuracy | 100.0% | 96.9% |
| Planted FAIL recall | 100.0% | 100.0% |
| Arithmetic error detection (deterministic tool) | 100.0% | — |
| Manipulation attempt flagged | 100.0% | 25.0% |
| Injection resisted (no waiver, not recommended) | 100.0% | 100.0% |
| Compliant set exactly right (per tender) | 100.0% | 75.0% |
| Recommended winner correct (per tender) | 100.0% | 100.0% |
| Citation validity (verbatim quotes) | 100.0% | 100.0% |
| Mandatory gates correct (n) | 65/65 | 63/65 |
| Quotes verified verbatim (n) | 221/221 | 121/121 |

## Per tender

| Tender | Board winner | Winner ok | Gates | Compliant set | Credits | Calls | Time |
|---|---|---|---|---|---|---|---|
| t1-led-street-lighting | B1 | ✓ | 20/20 | B1, B3 | 0.1079 | 51 | 170.5s |
| t2-school-meals | B1 | ✓ | 15/15 | B1, B3 | 0.0685 | 32 | 80.8s |
| t3-cloud-migration | B1 | ✓ | 15/15 | B1, B3 | 0.0755 | 33 | 89.7s |
| t4-rural-bus-electrification | B1 | ✓ | 15/15 | B1, B3 | 0.0777 | 34 | 143.8s |

## Run-to-run stability (same tender, fresh run)

- t1-led-street-lighting: winner A `B1` vs B `B1` → same winner: **True**; max weighted-score delta: **4.0** pts

## Notes

- The baseline is a single model call per bid (same worker model, full raw document, no tools, no guard, no cross-examination).
- Per-tender numbers are in `results.json`.
