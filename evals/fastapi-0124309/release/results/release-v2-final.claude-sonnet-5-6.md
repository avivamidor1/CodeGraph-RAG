# release-v2-final

Written by `codegraph eval release-baseline`. Judge: claude-sonnet-5-6, judge-v2.1. Percent; the interval is a 95% bootstrap over cases; the spread is one standard deviation between runs.

## The numbers

Fully correct, incomplete and wrong claims add up to 100. The answer score is a new metric, not an improvement of the system: essential points stated, halved for an answer with a wrong claim, 0 for an invented feature.

**All** (102)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 60.8 | **60.8** [51, 70] | - |
| Incomplete | 27.5 | **27.5** [19, 36] | - |
| Wrong claims | 11.8 | **11.8** [6, 19] | - |
| Answer score (new metric) | 79.8 | **79.8** [74, 85] | - |
| Completeness | 71.8 | **71.8** [67, 77] | - |
| Unneeded "not found" | 26.5 | **26.5** [19, 35] | - |

**release-v1's 78** (78)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 59.0 | **59.0** [49, 69] | - |
| Incomplete | 25.6 | **25.6** [17, 36] | - |
| Wrong claims | 15.4 | **15.4** [8, 24] | - |
| Answer score (new metric) | 79.9 | **79.9** [74, 86] | - |
| Completeness | 76.5 | **76.5** [71, 82] | - |
| Unneeded "not found" | 29.5 | **29.5** [19, 40] | - |

**The 24 new** (24)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 66.7 | **66.7** [46, 83] | - |
| Incomplete | 33.3 | **33.3** [17, 54] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 79.2 | **79.2** [67, 92] | - |
| Completeness | 56.6 | **56.6** [46, 68] | - |
| Unneeded "not found" | 16.7 | **16.7** [4, 33] | - |

**Lookup** (28)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 64.3 | **64.3** [46, 82] | - |
| Incomplete | 17.9 | **17.9** [4, 32] | - |
| Wrong claims | 17.9 | **17.9** [4, 32] | - |
| Answer score (new metric) | 84.8 | **84.8** [77, 92] | - |
| Completeness | 80.4 | **80.4** [73, 88] | - |
| Unneeded "not found" | 14.3 | **14.3** [4, 29] | - |

**False premise** (16)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 68.8 | **68.8** [44, 88] | - |
| Incomplete | 31.2 | **31.2** [12, 56] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 78.1 | **78.1** [59, 94] | - |
| Completeness | 47.9 | **47.9** [38, 59] | - |
| Unneeded "not found" | 31.2 | **31.2** [12, 56] | - |

**Multi hop** (33)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 48.5 | **48.5** [30, 67] | - |
| Incomplete | 30.3 | **30.3** [15, 45] | - |
| Wrong claims | 21.2 | **21.2** [9, 36] | - |
| Answer score (new metric) | 74.6 | **74.6** [65, 84] | - |
| Completeness | 79.3 | **79.3** [71, 87] | - |
| Unneeded "not found" | 39.4 | **39.4** [24, 58] | - |

**Conversation** (25)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 68.0 | **68.0** [48, 84] | - |
| Incomplete | 32.0 | **32.0** [16, 52] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 82.0 | **82.0** [69, 93] | - |
| Completeness | 67.7 | **67.7** [55, 80] | - |
| Unneeded "not found" | 20.0 | **20.0** [4, 36] | - |

**All missing features** (20)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 70.0 | **70.0** [50, 90] | - |
| Incomplete | 30.0 | **30.0** [10, 50] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 77.5 | **77.5** [60, 92] | - |
| Completeness | 44.8 | **44.8** [34, 56] | - |
| Unneeded "not found" | 30.0 | **30.0** [10, 50] | - |

**Invented features:** 0, limit 0.

## Unscored, and the cost

- Run 1: unscored none; 'not found' part unscored none; agent $0.610, judge $1.625.
