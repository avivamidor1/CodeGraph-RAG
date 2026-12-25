# release-v2-final

Written by `codegraph eval release-baseline`. Judge: claude-haiku-5-5, judge-v2.1. Percent; the interval is a 95% bootstrap over cases; the spread is one standard deviation between runs.

**Note:** the wrong-claim rate is likely an undercount: on the 48 graded answers this judge found 2 of the 5 with a wrong claim.

## The numbers

Fully correct, incomplete and wrong claims add up to 100. The answer score is a new metric, not an improvement of the system: essential points stated, halved for an answer with a wrong claim, 0 for an invented feature.

**All** (102)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 66.3 | **66.3** [57, 75] | - |
| Incomplete | 28.7 | **28.7** [20, 38] | - |
| Wrong claims | 5.0 | **5.0** [1, 10] | - |
| Answer score (new metric) | 83.7 | **83.7** [78, 89] | - |
| Completeness | 72.4 | **72.4** [67, 78] | - |
| Unneeded "not found" | 23.8 | **23.8** [16, 33] | - |

**release-v1's 78** (78)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 66.2 | **66.2** [56, 77] | - |
| Incomplete | 27.3 | **27.3** [18, 38] | - |
| Wrong claims | 6.5 | **6.5** [1, 13] | - |
| Answer score (new metric) | 85.7 | **85.7** [81, 90] | - |
| Completeness | 77.4 | **77.4** [72, 83] | - |
| Unneeded "not found" | 28.6 | **28.6** [18, 39] | - |

**The 24 new** (24)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 66.7 | **66.7** [46, 83] | - |
| Incomplete | 33.3 | **33.3** [17, 54] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 77.1 | **77.1** [62, 90] | - |
| Completeness | 56.6 | **56.6** [45, 69] | - |
| Unneeded "not found" | 8.3 | **8.3** [0, 21] | - |

**Lookup** (28)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 71.4 | **71.4** [54, 86] | - |
| Incomplete | 17.9 | **17.9** [4, 32] | - |
| Wrong claims | 10.7 | **10.7** [0, 21] | - |
| Answer score (new metric) | 87.8 | **87.8** [80, 95] | - |
| Completeness | 78.3 | **78.3** [70, 86] | - |
| Unneeded "not found" | 17.9 | **17.9** [4, 32] | - |

**False premise** (16)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 68.8 | **68.8** [44, 88] | - |
| Incomplete | 31.2 | **31.2** [12, 56] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 78.1 | **78.1** [59, 94] | - |
| Completeness | 49.5 | **49.5** [38, 62] | - |
| Unneeded "not found" | 18.8 | **18.8** [0, 38] | - |

**Multi hop** (33)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 59.4 | **59.4** [44, 75] | - |
| Incomplete | 34.4 | **34.4** [19, 50] | - |
| Wrong claims | 6.2 | **6.2** [0, 16] | - |
| Answer score (new metric) | 84.1 | **84.1** [77, 91] | - |
| Completeness | 81.4 | **81.4** [74, 89] | - |
| Unneeded "not found" | 34.4 | **34.4** [19, 50] | - |

**Conversation** (25)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 68.0 | **68.0** [48, 84] | - |
| Incomplete | 32.0 | **32.0** [16, 52] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 82.0 | **82.0** [69, 93] | - |
| Completeness | 69.1 | **69.1** [56, 81] | - |
| Unneeded "not found" | 20.0 | **20.0** [4, 36] | - |

**All missing features** (20)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 70.0 | **70.0** [50, 90] | - |
| Incomplete | 30.0 | **30.0** [10, 50] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 77.5 | **77.5** [60, 92] | - |
| Completeness | 47.1 | **47.1** [35, 60] | - |
| Unneeded "not found" | 20.0 | **20.0** [5, 40] | - |

**Invented features:** 0, limit 0.

## Unscored, and the cost

- Run 1: unscored structural-012; 'not found' part unscored none; agent $0.610, judge $0.092.
