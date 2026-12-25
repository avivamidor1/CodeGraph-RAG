# release-v2-baseline-1, release-v2-baseline-2, release-v2-baseline-3

Written by `codegraph eval release-baseline`. Judge: claude-haiku-5-5, judge-v2.1. Percent; the interval is a 95% bootstrap over cases; the spread is one standard deviation between runs.

**Note:** the wrong-claim rate is likely an undercount: on the 48 graded answers this judge found 2 of the 5 with a wrong claim.

## The numbers

Fully correct, incomplete and wrong claims add up to 100. The answer score is a new metric, not an improvement of the system: essential points stated, halved for an answer with a wrong claim, 0 for an invented feature.

**All** (102)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 65.7 | 69.6 | 60.4 | **65.2** [57, 73] | 4.6 |
| Incomplete | 25.5 | 24.5 | 33.7 | **27.9** [21, 35] | 5.0 |
| Wrong claims | 8.8 | 5.9 | 5.9 | **6.9** [3, 11] | 1.8 |
| Answer score (new metric) | 80.4 | 80.6 | 78.3 | **79.7** [74, 85] | 1.8 |
| Completeness | 72.6 | 74.1 | 70.5 | **72.4** [67, 77] | 1.8 |
| Unneeded "not found" | 61.8 | 56.9 | 55.0 | **57.9** [50, 66] | 3.5 |

**release-v1's 78** (78)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 66.7 | 73.1 | 64.9 | **68.2** [59, 76] | 4.3 |
| Incomplete | 24.4 | 20.5 | 28.6 | **24.5** [17, 32] | 4.0 |
| Wrong claims | 9.0 | 6.4 | 6.5 | **7.3** [3, 13] | 2.1 |
| Answer score (new metric) | 83.0 | 84.2 | 82.9 | **83.4** [77, 89] | 1.8 |
| Completeness | 78.0 | 79.3 | 78.0 | **78.4** [73, 83] | 1.4 |
| Unneeded "not found" | 66.7 | 59.0 | 56.6 | **60.7** [52, 70] | 5.3 |

**The 24 new** (24)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 62.5 | 58.3 | 45.8 | **55.6** [39, 72] | 8.7 |
| Incomplete | 29.2 | 37.5 | 50.0 | **38.9** [25, 54] | 10.5 |
| Wrong claims | 8.3 | 4.2 | 4.2 | **5.6** [0, 14] | 3.4 |
| Answer score (new metric) | 71.9 | 68.8 | 63.5 | **68.1** [54, 81] | 4.8 |
| Completeness | 55.2 | 57.3 | 46.2 | **52.9** [44, 62] | 5.9 |
| Unneeded "not found" | 45.8 | 50.0 | 50.0 | **48.6** [31, 65] | 5.9 |

**Lookup** (28)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 82.1 | 89.3 | 78.6 | **83.3** [73, 93] | 5.8 |
| Incomplete | 10.7 | 10.7 | 21.4 | **14.3** [5, 25] | 6.2 |
| Wrong claims | 7.1 | 0.0 | 0.0 | **2.4** [0, 6] | 4.1 |
| Answer score (new metric) | 89.3 | 92.9 | 89.6 | **90.6** [83, 96] | 3.5 |
| Completeness | 78.0 | 80.0 | 79.4 | **79.1** [71, 86] | 2.6 |
| Unneeded "not found" | 67.9 | 50.0 | 53.6 | **57.1** [42, 73] | 9.4 |

**False premise** (16)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 62.5 | 56.2 | 50.0 | **56.2** [38, 75] | 9.5 |
| Incomplete | 37.5 | 43.8 | 50.0 | **43.8** [25, 63] | 9.5 |
| Wrong claims | 0.0 | 0.0 | 0.0 | **0.0** [0, 0] | 0.0 |
| Answer score (new metric) | 71.9 | 65.6 | 65.6 | **67.7** [49, 84] | 5.7 |
| Completeness | 47.4 | 46.4 | 45.3 | **46.4** [36, 57] | 4.6 |
| Unneeded "not found" | 43.8 | 50.0 | 56.2 | **50.0** [29, 71] | 8.1 |

**Multi hop** (33)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 54.5 | 63.6 | 50.0 | **56.1** [41, 70] | 6.9 |
| Incomplete | 33.3 | 24.2 | 37.5 | **31.7** [19, 43] | 6.8 |
| Wrong claims | 12.1 | 12.1 | 12.5 | **12.2** [5, 23] | 4.3 |
| Answer score (new metric) | 80.4 | 82.1 | 80.6 | **81.0** [72, 88] | 2.4 |
| Completeness | 83.4 | 86.3 | 84.3 | **84.7** [79, 90] | 2.1 |
| Unneeded "not found" | 72.7 | 72.7 | 62.5 | **69.3** [58, 81] | 6.3 |

**Conversation** (25)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 64.0 | 64.0 | 60.0 | **62.7** [47, 79] | 6.1 |
| Incomplete | 24.0 | 28.0 | 32.0 | **28.0** [15, 41] | 6.9 |
| Wrong claims | 12.0 | 8.0 | 8.0 | **9.3** [0, 21] | 3.3 |
| Answer score (new metric) | 76.0 | 74.3 | 70.7 | **73.7** [60, 86] | 4.0 |
| Completeness | 68.4 | 69.1 | 58.9 | **65.5** [54, 76] | 5.7 |
| Unneeded "not found" | 52.0 | 48.0 | 45.8 | **48.6** [31, 67] | 4.6 |

**All missing features** (20)

| | Run 1 | Run 2 | Run 3 | Mean | Spread |
|---|---|---|---|---|---|
| Fully correct | 60.0 | 50.0 | 45.0 | **51.7** [35, 68] | 8.2 |
| Incomplete | 40.0 | 50.0 | 55.0 | **48.3** [32, 65] | 8.2 |
| Wrong claims | 0.0 | 0.0 | 0.0 | **0.0** [0, 0] | 0.0 |
| Answer score (new metric) | 67.5 | 57.5 | 57.5 | **60.8** [43, 78] | 5.8 |
| Completeness | 42.8 | 41.3 | 40.5 | **41.6** [32, 52] | 3.9 |
| Unneeded "not found" | 45.0 | 45.0 | 47.4 | **45.8** [28, 65] | 7.1 |

## Limits these runs give

| | Run 1 | Run 2 | Run 3 | Mean | Spread | Limit |
|---|---|---|---|---|---|---|
| Fully correct | 65.7 | 69.6 | 60.4 | **65.2** [57, 73] | 4.6 | at least 55 |
| Fully correct, lookup | 82.1 | 89.3 | 78.6 | **83.3** [73, 93] | 5.8 | at least 71 |
| Fully correct, multi hop | 54.5 | 63.6 | 50.0 | **56.1** [41, 70] | 6.9 | at least 42 |
| Fully correct, conversation | 64.0 | 64.0 | 60.0 | **62.7** [47, 79] | 6.1 | at least 50 |
| Fully correct, all missing features | 60.0 | 50.0 | 45.0 | **51.7** [35, 68] | 8.2 | at least 35 |
| Completeness | 72.6 | 74.1 | 70.5 | **72.4** [67, 77] | 1.8 | at least 68 |
| Wrong claims | 8.8 | 5.9 | 5.9 | **6.9** [3, 11] | 1.8 | at most 11 |
| Unneeded "not found" | 61.8 | 56.9 | 55.0 | **57.9** [50, 66] | 3.5 | at most 65 |
| Evidence in context | 84.1 | 86.4 | 85.3 | **85.3** [79, 91] | 1.2 | at least 82 |
| Evidence in context, multi-hop | 79.6 | 84.0 | 80.4 | **81.4** [73, 89] | 2.3 | at least 76 |
| Evidence in context, verified set | 75.6 | 78.2 | 78.1 | **77.3** [64, 90] | 1.8 | at least 73 |
| Evidence cited | 79.4 | 83.6 | 84.0 | **82.3** [76, 88] | 2.5 | at least 77 |
| Library citations, verified set | 69.6 | 72.3 | 72.5 | **71.5** [60, 81] | 1.6 | at least 68 |
| Route, v1 questions | 83.7 | 83.7 | 81.4 | **82.9** [71, 93] | 1.3 | at least 80 |
| Passed the agent's own check | 100.0 | 98.9 | 98.9 | **99.3** [98, 100] | 0.9 | at least 97 |
| Passed through unchanged | 90.0 | 80.0 | 90.0 | **86.7** [67, 100] | 5.8 | at least 75 |
| Names kept in follow-ups | 86.7 | 73.3 | 80.0 | **80.0** [62, 96] | 6.7 | at least 66 |

**Invented features:** 0, limit 0.

## Cases that changed between runs

Fully correct in every run: 49. In some: 32. In none: 21.

| Case | Category | Run 1 | Run 2 | Run 3 |
|---|---|---|---|---|
| lookup-001 | lookup | wrong claim | yes | yes |
| lookup-002 | lookup | yes | yes | no |
| explanation-003 | lookup | yes | no | no |
| explanation-011 | lookup | wrong claim | yes | yes |
| explanation-014 | lookup | yes | yes | no |
| structural-006 | multi_hop | wrong claim | yes | no |
| multi_hop-002 | multi_hop | no | yes | no |
| multi_hop-004 | multi_hop | yes | yes | no |
| multi_hop-005 | multi_hop | yes | no | yes |
| multi_hop-015 | multi_hop | no | yes | no |
| F01 | multi_hop | no | yes | yes |
| F02 | lookup | no | yes | no |
| F06 | lookup | no | no | yes |
| F12 | lookup | yes | yes | no |
| F14 | multi_hop | no | yes | no |
| F18 | multi_hop | yes | no | yes |
| F19 | multi_hop | yes | yes | wrong claim |
| F20 | multi_hop | yes | yes | no |
| conv-001 | conversation | no | yes | no |
| conv-020 | conversation | yes | no | no |
| conv-023 | conversation | yes | no | yes |
| conv-026 | conversation | no | yes | yes |
| conv-031 | conversation | no | no | yes |
| lookup-025 | false_premise | yes | no | yes |
| lookup-026 | false_premise | yes | no | no |
| lookup-027 | false_premise | no | yes | yes |
| lookup-028 | false_premise | no | no | yes |
| lookup-030 | false_premise | yes | yes | no |
| explanation-029 | false_premise | yes | yes | no |
| explanation-030 | false_premise | yes | yes | no |
| conv-105 | conversation | yes | yes | no |
| conv-108 | conversation | yes | yes | no |

## Unscored, and the cost

- Run 1: unscored none; 'not found' part unscored none; agent $0.621, judge $0.098.
- Run 2: unscored none; 'not found' part unscored none; agent $0.614, judge $0.101.
- Run 3: unscored structural-015; 'not found' part unscored conv-021; agent $0.634, judge $0.104.
