# release-v2-baseline-1

Written by `codegraph eval release-baseline`. Judge: claude-sonnet-5-6, judge-v2.1. Percent; the interval is a 95% bootstrap over cases; the spread is one standard deviation between runs.

## The numbers

Fully correct, incomplete and wrong claims add up to 100. The answer score is a new metric, not an improvement of the system: essential points stated, halved for an answer with a wrong claim, 0 for an invented feature.

**All** (102)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 59.8 | **59.8** [50, 70] | - |
| Incomplete | 23.5 | **23.5** [16, 32] | - |
| Wrong claims | 16.7 | **16.7** [10, 25] | - |
| Answer score (new metric) | 76.9 | **76.9** [71, 83] | - |
| Completeness | 71.7 | **71.7** [66, 77] | - |
| Unneeded "not found" | 60.8 | **60.8** [52, 70] | - |

**release-v1's 78** (78)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 57.7 | **57.7** [47, 68] | - |
| Incomplete | 21.8 | **21.8** [13, 31] | - |
| Wrong claims | 20.5 | **20.5** [12, 29] | - |
| Answer score (new metric) | 76.8 | **76.8** [70, 83] | - |
| Completeness | 76.6 | **76.6** [71, 82] | - |
| Unneeded "not found" | 65.4 | **65.4** [55, 76] | - |

**The 24 new** (24)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 66.7 | **66.7** [46, 83] | - |
| Incomplete | 29.2 | **29.2** [12, 46] | - |
| Wrong claims | 4.2 | **4.2** [0, 12] | - |
| Answer score (new metric) | 77.1 | **77.1** [62, 90] | - |
| Completeness | 55.6 | **55.6** [45, 67] | - |
| Unneeded "not found" | 45.8 | **45.8** [25, 67] | - |

**Lookup** (28)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 78.6 | **78.6** [64, 93] | - |
| Incomplete | 10.7 | **10.7** [0, 21] | - |
| Wrong claims | 10.7 | **10.7** [0, 21] | - |
| Answer score (new metric) | 88.1 | **88.1** [79, 96] | - |
| Completeness | 78.0 | **78.0** [70, 86] | - |
| Unneeded "not found" | 67.9 | **67.9** [50, 86] | - |

**False premise** (16)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 68.8 | **68.8** [44, 88] | - |
| Incomplete | 31.2 | **31.2** [12, 56] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 78.1 | **78.1** [59, 94] | - |
| Completeness | 45.8 | **45.8** [36, 56] | - |
| Unneeded "not found" | 43.8 | **43.8** [19, 69] | - |

**Multi hop** (33)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 36.4 | **36.4** [21, 55] | - |
| Incomplete | 30.3 | **30.3** [15, 45] | - |
| Wrong claims | 33.3 | **33.3** [18, 48] | - |
| Answer score (new metric) | 67.7 | **67.7** [58, 77] | - |
| Completeness | 80.9 | **80.9** [72, 89] | - |
| Unneeded "not found" | 69.7 | **69.7** [55, 85] | - |

**Conversation** (25)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 64.0 | **64.0** [44, 84] | - |
| Incomplete | 24.0 | **24.0** [8, 40] | - |
| Wrong claims | 12.0 | **12.0** [0, 24] | - |
| Answer score (new metric) | 75.7 | **75.7** [61, 89] | - |
| Completeness | 68.9 | **68.9** [56, 81] | - |
| Unneeded "not found" | 52.0 | **52.0** [32, 72] | - |

**All missing features** (20)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 65.0 | **65.0** [45, 85] | - |
| Incomplete | 35.0 | **35.0** [15, 55] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Answer score (new metric) | 72.5 | **72.5** [55, 90] | - |
| Completeness | 41.6 | **41.6** [33, 51] | - |
| Unneeded "not found" | 40.0 | **40.0** [20, 60] | - |

**Invented features:** 0, limit 0.

## Unscored, and the cost

- Run 1: unscored none; 'not found' part unscored none; agent $0.621, judge $1.642.
