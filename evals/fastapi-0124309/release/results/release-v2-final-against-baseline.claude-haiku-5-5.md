# Final against Baseline (three runs)

Written by `codegraph eval release-compare`: the same cases before and after, averaged over 3 and 1 run(s). Judge: claude-haiku-5-5, judge-v2.1. Percent; the interval is a 95% paired bootstrap over cases, and *clear* means it excludes zero.

Fully correct, incomplete and wrong claims add up to 100. The answer score is a new metric, not an improvement of the system: essential points stated, halved for an answer with a wrong claim, 0 for an invented feature.

**All** (102)

| | n | Baseline (three runs) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 100 | 66.3 | 67.0 | +0.7 [-7.7, +9.0] |
| Incomplete | 100 | 28.0 | 29.0 | +1.0 [-6.7, +8.3] |
| Wrong claims | 100 | 5.7 | 4.0 | -1.7 [-7.0, +3.7] |
| Answer score (new metric) | 100 | 80.8 | 84.1 | +3.3 [-1.4, +8.3] |
| Completeness | 100 | 72.4 | 72.4 | -0.0 [-3.2, +3.1] |
| Unneeded "not found" | 99 | 57.2 | 23.2 | -34.0 [-43.8, -24.2], clear |

**Lookup** (28)

| | n | Baseline (three runs) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 28 | 83.3 | 71.4 | -11.9 [-28.6, +3.6] |
| Incomplete | 28 | 14.3 | 17.9 | +3.6 [-6.0, +14.3] |
| Wrong claims | 28 | 2.4 | 10.7 | +8.3 [-2.4, +21.4] |
| Answer score (new metric) | 28 | 90.6 | 87.8 | -2.8 [-10.9, +4.6] |
| Completeness | 28 | 79.1 | 78.3 | -0.9 [-6.8, +4.8] |
| Unneeded "not found" | 28 | 57.1 | 17.9 | -39.3 [-59.5, -19.0], clear |

**False premise** (16)

| | n | Baseline (three runs) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 16 | 56.2 | 68.8 | +12.5 [-8.3, +33.3] |
| Incomplete | 16 | 43.8 | 31.2 | -12.5 [-33.3, +8.3] |
| Wrong claims | 16 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |
| Answer score (new metric) | 16 | 67.7 | 78.1 | +10.4 [-3.1, +26.0] |
| Completeness | 16 | 46.4 | 49.5 | +3.1 [-5.6, +10.6] |
| Unneeded "not found" | 16 | 50.0 | 18.8 | -31.2 [-52.1, -10.4], clear |

**Multi hop** (33)

| | n | Baseline (three runs) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 31 | 59.1 | 61.3 | +2.2 [-15.1, +18.3] |
| Incomplete | 31 | 32.3 | 35.5 | +3.2 [-8.6, +17.2] |
| Wrong claims | 31 | 8.6 | 3.2 | -5.4 [-15.1, +4.3] |
| Answer score (new metric) | 31 | 84.6 | 85.6 | +1.0 [-5.6, +7.6] |
| Completeness | 31 | 85.5 | 81.6 | -3.9 [-8.9, +0.8] |
| Unneeded "not found" | 31 | 68.8 | 35.5 | -33.3 [-49.5, -17.2], clear |

**Conversation** (25)

| | n | Baseline (three runs) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 25 | 62.7 | 68.0 | +5.3 [-8.0, +20.0] |
| Incomplete | 25 | 28.0 | 32.0 | +4.0 [-13.3, +21.3] |
| Wrong claims | 25 | 9.3 | 0.0 | -9.3 [-21.3, +0.0] |
| Answer score (new metric) | 25 | 73.7 | 82.0 | +8.3 [-2.1, +21.1] |
| Completeness | 25 | 65.5 | 69.1 | +3.7 [-3.2, +10.9] |
| Unneeded "not found" | 24 | 47.2 | 16.7 | -30.6 [-48.6, -13.9], clear |

**All missing features** (20)

| | n | Baseline (three runs) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 20 | 51.7 | 70.0 | +18.3 [-3.3, +40.0] |
| Incomplete | 20 | 48.3 | 30.0 | -18.3 [-40.0, +3.3] |
| Wrong claims | 20 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |
| Answer score (new metric) | 20 | 60.8 | 77.5 | +16.7 [+0.0, +35.0] |
| Completeness | 20 | 41.6 | 47.1 | +5.5 [-2.8, +13.6] |
| Unneeded "not found" | 19 | 43.9 | 15.8 | -28.1 [-47.4, -10.5], clear |

**Fully correct more often** (25)

**Less often** (19)

**Answer score higher** (31)

**Answer score lower** (20)
