# release-v2-baseline-1

Written by `codegraph eval release-baseline`. Judge: claude-sonnet-5-6, judge-v2.1. Percent; the interval is a 95% bootstrap over cases; the spread is one standard deviation between runs.

## The four numbers

**All** (102)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 59.8 | **59.8** [50, 70] | - |
| Completeness | 71.7 | **71.7** [66, 77] | - |
| Wrong claims | 16.7 | **16.7** [10, 25] | - |
| Unneeded "not found" | 60.8 | **60.8** [52, 70] | - |

**release-v1's 78** (78)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 57.7 | **57.7** [47, 68] | - |
| Completeness | 76.6 | **76.6** [71, 82] | - |
| Wrong claims | 20.5 | **20.5** [12, 29] | - |
| Unneeded "not found" | 65.4 | **65.4** [55, 76] | - |

**The 24 new** (24)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 66.7 | **66.7** [46, 83] | - |
| Completeness | 55.6 | **55.6** [45, 67] | - |
| Wrong claims | 4.2 | **4.2** [0, 12] | - |
| Unneeded "not found" | 45.8 | **45.8** [25, 67] | - |

**Lookup** (28)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 78.6 | **78.6** [64, 93] | - |
| Completeness | 78.0 | **78.0** [70, 86] | - |
| Wrong claims | 10.7 | **10.7** [0, 21] | - |
| Unneeded "not found" | 67.9 | **67.9** [50, 86] | - |

**False premise** (16)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 68.8 | **68.8** [44, 88] | - |
| Completeness | 45.8 | **45.8** [36, 56] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Unneeded "not found" | 43.8 | **43.8** [19, 69] | - |

**Multi hop** (33)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 36.4 | **36.4** [21, 55] | - |
| Completeness | 80.9 | **80.9** [72, 89] | - |
| Wrong claims | 33.3 | **33.3** [18, 48] | - |
| Unneeded "not found" | 69.7 | **69.7** [55, 85] | - |

**Conversation** (25)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 64.0 | **64.0** [44, 84] | - |
| Completeness | 68.9 | **68.9** [56, 81] | - |
| Wrong claims | 12.0 | **12.0** [0, 24] | - |
| Unneeded "not found" | 52.0 | **52.0** [32, 72] | - |

**All missing features** (20)

| | Run 1 | Mean | Spread |
|---|---|---|---|
| Fully correct | 65.0 | **65.0** [45, 85] | - |
| Completeness | 41.6 | **41.6** [33, 51] | - |
| Wrong claims | 0.0 | **0.0** [0, 0] | - |
| Unneeded "not found" | 40.0 | **40.0** [20, 60] | - |

**Invented features:** 0, limit 0.

## Unscored, and the cost

- Run 1: unscored none; 'not found' part unscored none; agent $0.621, judge $1.642.
