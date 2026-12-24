# The agent against One search

Written by `codegraph eval release-compare`: the same cases before and after, averaged over 1 and 1 run(s). Judge: claude-haiku-5-5, judge-v2.1. Percent; the interval is a 95% paired bootstrap over cases, and *clear* means it excludes zero.

**All** (50)

| | n | One search | The agent | Difference |
|---|---|---|---|---|
| Fully correct | 49 | 63.3 | 75.5 | +12.2 [+2.0, +22.4], clear |
| Completeness | 49 | 70.1 | 77.0 | +6.9 [+0.9, +13.6], clear |
| Wrong claims | 49 | 2.0 | 6.1 | +4.1 [-4.1, +12.2] |
| Unneeded "not found" | 49 | 14.3 | 46.9 | +32.7 [+16.3, +49.0], clear |

**Lookup** (14)

| | n | One search | The agent | Difference |
|---|---|---|---|---|
| Fully correct | 14 | 100.0 | 100.0 | +0.0 [+0.0, +0.0] |
| Completeness | 14 | 77.1 | 76.5 | -0.6 [-9.5, +8.3] |
| Wrong claims | 14 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |
| Unneeded "not found" | 14 | 21.4 | 42.9 | +21.4 [-21.4, +57.1] |

**Explanation** (13)

| | n | One search | The agent | Difference |
|---|---|---|---|---|
| Fully correct | 12 | 75.0 | 100.0 | +25.0 [+0.0, +50.0] |
| Completeness | 12 | 75.8 | 80.1 | +4.3 [-6.5, +16.7] |
| Wrong claims | 12 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |
| Unneeded "not found" | 12 | 8.3 | 50.0 | +41.7 [+16.7, +66.7], clear |

**Structural** (11)

| | n | One search | The agent | Difference |
|---|---|---|---|---|
| Fully correct | 11 | 72.7 | 72.7 | +0.0 [-27.3, +27.3] |
| Completeness | 11 | 76.2 | 89.8 | +13.6 [+0.0, +36.4] |
| Wrong claims | 11 | 9.1 | 18.2 | +9.1 [-18.2, +36.4] |
| Unneeded "not found" | 11 | 27.3 | 54.5 | +27.3 [+0.0, +54.5] |

**Multi hop** (12)

| | n | One search | The agent | Difference |
|---|---|---|---|---|
| Fully correct | 12 | 0.0 | 25.0 | +25.0 [+0.0, +50.0] |
| Completeness | 12 | 50.4 | 62.5 | +12.1 [+1.5, +22.9], clear |
| Wrong claims | 12 | 0.0 | 8.3 | +8.3 [+0.0, +25.0] |
| Unneeded "not found" | 12 | 0.0 | 41.7 | +41.7 [+16.7, +66.7], clear |

**All missing features** (2)

| | n | One search | The agent | Difference |
|---|---|---|---|---|
| Fully correct | 1 | 0.0 | 100.0 | +100.0 [+100.0, +100.0] |
| Completeness | 1 | 25.0 | 25.0 | +0.0 [+0.0, +0.0] |
| Wrong claims | 1 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |
| Unneeded "not found" | 1 | 0.0 | 0.0 | +0.0 [+0.0, +0.0] |

**Fully correct more often** (7)

**Less often** (1)
