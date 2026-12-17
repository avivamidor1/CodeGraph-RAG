# Agent run report: dev, 20 questions (prompt v2, 2026-12-10T12:36:12+00:00, cache False)

Cost $0.768 in all, mean $0.0384, p50 $0.0377, $38.40 per 1,000 questions. Time p50 13.9 s, p95 22.2 s.

## Cost by model
| Model | Cost | Share | Usage |
|---|---|---|---|
| claude-sonnet-5-5 | $0.6735 | 87.7% | input 280,016, output 11,344 |
| rerank-3 | $0.0437 | 5.7% | input 873,562 |
| jev-1.14.0 | $0.0274 | 3.6% | input 652,025, output 33,517 |
| claude-haiku-5-5 | $0.0234 | 3.0% | input 163,635, output 13,660, cache_read_input_tokens 19,326 |
| voyage-code-4 | $0.0001 | 0.0% | input 1,041 |

## Cost and time by node
| Node | Cost share | Time share | Visits | p50 s | p95 s |
|---|---|---|---|---|---|
| generate | 87.7% | 31.5% | 24 | 3.80 | 5.29 |
| rewrite_query | 0.7% | 25.8% | 28 | 2.46 | 3.46 |
| hybrid_search | 5.7% | 16.0% | 44 | 0.76 | 1.82 |
| graph_search | 2.2% | 13.4% | 11 | 3.04 | 5.47 |
| route | 0.2% | 6.7% | 20 | 0.20 | 3.31 |
| grade_context | 2.4% | 4.5% | 48 | 0.24 | 0.34 |
| grounding_check | 1.1% | 2.0% | 22 | 0.23 | 0.31 |
| merge | 0.0% | 0.0% | 48 | 0.00 | 0.00 |

## The answer's context
Chunk tokens in the final contexts 118,690, in cited chunks 47,243 (39.8%). Essential gold chunks by their last label: {'relevant': 38, 'partial': 2}.

| Last grade label | Chunks | Cited | Tokens | Token share | Cited tokens |
|---|---|---|---|---|---|
| partial | 145 | 21 | 62,761 | 52.9% | 7,214 |
| relevant | 115 | 85 | 55,929 | 47.1% | 40,029 |

| Source kind | Chunks | Cited | Tokens | Token share | Cited tokens |
|---|---|---|---|---|---|
| doc | 35 | 13 | 10,828 | 9.1% | 3,424 |
| example | 23 | 9 | 4,523 | 3.8% | 1,836 |
| library | 102 | 58 | 56,881 | 47.9% | 33,150 |
| test | 100 | 26 | 46,458 | 39.1% | 8,833 |

| Question | Status | Chunks | Context tokens | Chunk tokens | Cited chunks | Cited tokens |
|---|---|---|---|---|---|---|
| lookup-004 | answered | 13 | 3693 | 2,631 | 5 | 756 |
| lookup-011 | partial | 17 | 18657 | 15,182 | 3 | 2,678 |
| lookup-016 | answered | 10 | 5927 | 4,790 | 8 | 2,849 |
| lookup-018 | answered | 13 | 12184 | 9,841 | 5 | 3,886 |
| explanation-002 | answered | 19 | 3682 | 2,487 | 7 | 1,323 |
| explanation-004 | answered | 9 | 6643 | 5,292 | 5 | 4,001 |
| explanation-006 | partial | 19 | 7766 | 5,958 | 5 | 1,500 |
| explanation-008 | answered | 10 | 2826 | 2,012 | 6 | 1,887 |
| explanation-009 | partial | 17 | 9340 | 7,411 | 5 | 1,449 |
| structural-005 | partial | 18 | 21746 | 16,548 | 11 | 11,543 |
| structural-008 | partial | 13 | 3934 | 2,141 | 9 | 1,751 |
| structural-010 | answered | 11 | 3821 | 2,379 | 4 | 200 |
| structural-014 | answered | 10 | 4239 | 3,082 | 3 | 1,603 |
| structural-016 | partial | 9 | 3075 | 1,669 | 7 | 1,248 |
| multi_hop-003 | answered | 19 | 9699 | 7,602 | 6 | 1,034 |
| multi_hop-008 | partial | 19 | 14099 | 11,037 | 5 | 4,103 |
| multi_hop-009 | partial | 18 | 20952 | 14,585 | 7 | 4,287 |
| multi_hop-016 | partial | 16 | 6188 | 4,043 | 5 | 1,145 |

## The loop
Rewrites 28 (22 on answerable questions); rewrites that added an essential group, by round: {1: 3}; rounds that lost one: {2: 1}.
Complete contexts not answered: lookup-011, explanation-006, explanation-009, structural-005, structural-008, structural-016. Answered without every essential group: explanation-008, structural-014, multi_hop-003.

| Question | Status | Rewrites | Yes probability by round | Essential recall by round |
|---|---|---|---|---|
| lookup-004 | answered | 1 | 0.88, 0.92 | 1.00, 1.00 |
| lookup-011 | partial | 2 | 0.86, 0.87, 0.86 | 1.00, 1.00, 1.00 |
| lookup-016 | answered | 0 | 0.94 | 1.00 |
| lookup-018 | answered | 1 | 0.89, 0.90 | 1.00, 1.00 |
| lookup-019 | refused | 2 | 0.43, 0.29, 0.23 | - |
| lookup-020 | refused | 2 | 0.46, 0.37, 0.32 | - |
| explanation-002 | answered | 1 | 0.86, 0.92 | 0.50, 1.00 |
| explanation-004 | answered | 0 | 0.92 | 1.00 |
| explanation-006 | partial | 2 | 0.85, 0.86, 0.83 | 1.00, 1.00, 1.00 |
| explanation-008 | answered | 0 | 0.90 | 0.33 |
| explanation-009 | partial | 2 | 0.89, 0.85, 0.86 | 1.00, 1.00, 1.00 |
| structural-005 | partial | 2 | 0.69, 0.87, 0.80 | 1.00, 1.00, 1.00 |
| structural-008 | partial | 2 | 0.57, 0.70, 0.75 | 1.00, 1.00, 1.00 |
| structural-010 | answered | 1 | 0.80, 0.92 | 1.00, 1.00 |
| structural-014 | answered | 0 | 0.91 | 0.00 |
| structural-016 | partial | 2 | 0.85, 0.80, 0.83 | 0.00, 1.00, 1.00 |
| multi_hop-003 | answered | 2 | 0.89, 0.89, 0.90 | 0.50, 0.50, 0.50 |
| multi_hop-008 | partial | 2 | 0.71, 0.87, 0.87 | 0.25, 0.75, 0.50 |
| multi_hop-009 | partial | 2 | 0.80, 0.79, 0.82 | 0.75, 0.75, 0.75 |
| multi_hop-016 | partial | 2 | 0.35, 0.31, 0.33 | - |

## Routing
- structural-014: routed lookup, gold structural, confidence 0.56
- multi_hop-003: routed lookup, gold both, confidence 0.37
- multi_hop-008: routed lookup, gold both, confidence 0.24

| Fallback below | Misroutes covered | Correct routes moved to both |
|---|---|---|
| 0.5 | multi_hop-003, multi_hop-008 | structural-005 |
| 0.6 | structural-014, multi_hop-003, multi_hop-008 | structural-005, structural-016 |
| 0.7 | structural-014, multi_hop-003, multi_hop-008 | explanation-004, explanation-006, explanation-008, structural-005, structural-016 |
| 0.8 | structural-014, multi_hop-003, multi_hop-008 | lookup-018, explanation-004, explanation-006, explanation-008, structural-005, structural-016 |

## Graph tools
Calls 23 (22 ran, 1 repeats skipped, 0 over budget); outline tokens mean 280, max 1463, total 6,168; at most 30 chunks from one call.
