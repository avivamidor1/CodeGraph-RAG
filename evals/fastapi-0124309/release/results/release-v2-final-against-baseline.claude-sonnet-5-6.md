# Final against Baseline (run 1)

Written by `codegraph eval release-compare`: the same cases before and after, averaged over 1 and 1 run(s). Judge: claude-sonnet-5-6, judge-v2.1. Percent; the interval is a 95% paired bootstrap over cases, and *clear* means it excludes zero.

Fully correct, incomplete and wrong claims add up to 100. The answer score is a new metric, not an improvement of the system: essential points stated, halved for an answer with a wrong claim, 0 for an invented feature.

**All** (102)

| | n | Baseline (run 1) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 102 | 59.8 | 60.8 | +1.0 [-9.8, +10.8] |
| Incomplete | 102 | 23.5 | 27.5 | +3.9 [-5.9, +13.7] |
| Wrong claims | 102 | 16.7 | 11.8 | -4.9 [-12.7, +2.9] |
| Answer score (new metric) | 102 | 76.9 | 79.8 | +2.9 [-3.6, +9.3] |
| Completeness | 102 | 71.7 | 71.8 | +0.1 [-3.8, +4.2] |
| Unneeded "not found" | 102 | 60.8 | 26.5 | -34.3 [-44.1, -24.5], clear |

**Lookup** (28)

| | n | Baseline (run 1) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 28 | 78.6 | 64.3 | -14.3 [-35.7, +7.1] |
| Incomplete | 28 | 10.7 | 17.9 | +7.1 [-10.7, +25.0] |
| Wrong claims | 28 | 10.7 | 17.9 | +7.1 [-10.7, +25.0] |
| Answer score (new metric) | 28 | 88.1 | 84.8 | -3.3 [-13.7, +7.4] |
| Completeness | 28 | 78.0 | 80.4 | +2.3 [-4.8, +9.6] |
| Unneeded "not found" | 28 | 67.9 | 14.3 | -53.6 [-71.4, -35.7], clear |

**False premise** (16)

| | n | Baseline (run 1) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 16 | 68.8 | 68.8 | +0.0 [-25.0, +25.0] |
| Incomplete | 16 | 31.2 | 31.2 | +0.0 [-25.0, +25.0] |
| Wrong claims | 16 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |
| Answer score (new metric) | 16 | 78.1 | 78.1 | +0.0 [-18.8, +18.8] |
| Completeness | 16 | 45.8 | 47.9 | +2.1 [-5.7, +10.4] |
| Unneeded "not found" | 16 | 43.8 | 31.2 | -12.5 [-37.5, +12.5] |

**Multi hop** (33)

| | n | Baseline (run 1) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 33 | 36.4 | 48.5 | +12.1 [-6.1, +30.3] |
| Incomplete | 33 | 30.3 | 30.3 | +0.0 [-15.2, +15.2] |
| Wrong claims | 33 | 33.3 | 21.2 | -12.1 [-27.3, +3.0] |
| Answer score (new metric) | 33 | 67.7 | 74.6 | +6.8 [-2.3, +16.8] |
| Completeness | 33 | 80.9 | 79.3 | -1.6 [-8.6, +6.1] |
| Unneeded "not found" | 33 | 69.7 | 39.4 | -30.3 [-45.5, -15.2], clear |

**Conversation** (25)

| | n | Baseline (run 1) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 25 | 64.0 | 68.0 | +4.0 [-12.0, +20.0] |
| Incomplete | 25 | 24.0 | 32.0 | +8.0 [-12.0, +28.0] |
| Wrong claims | 25 | 12.0 | 0.0 | -12.0 [-24.0, +0.0] |
| Answer score (new metric) | 25 | 75.7 | 82.0 | +6.3 [-8.0, +21.3] |
| Completeness | 25 | 68.9 | 67.7 | -1.2 [-9.5, +7.1] |
| Unneeded "not found" | 25 | 52.0 | 20.0 | -32.0 [-52.0, -16.0], clear |

**All missing features** (20)

| | n | Baseline (run 1) | Final | Difference |
|---|---|---|---|---|
| Fully correct | 20 | 65.0 | 70.0 | +5.0 [-20.0, +30.0] |
| Incomplete | 20 | 35.0 | 30.0 | -5.0 [-30.0, +20.0] |
| Wrong claims | 20 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |
| Answer score (new metric) | 20 | 72.5 | 77.5 | +5.0 [-17.5, +27.5] |
| Completeness | 20 | 41.6 | 44.8 | +3.2 [-5.4, +11.9] |
| Unneeded "not found" | 20 | 40.0 | 30.0 | -10.0 [-30.0, +10.0] |

**Fully correct more often** (15)

**Less often** (14)

**Answer score higher** (21)

**Answer score lower** (18)
