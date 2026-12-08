# Stage 2: Evaluation dataset, version 1

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
Done early so every later stage can be measured. Write 60–80 questions over FastAPI in four categories (*lookup, explanation, structural, multi-hop*). Each question gets **gold chunk IDs**, a **gold route** label and a reference answer. LLM-generated candidates are allowed, but every one is checked by hand. The set is uploaded as a Langfuse dataset.

## Planned requirements (from Stage 1)
- **Questions about tests.** Test chunks outnumber library chunks about 9 to 1 (6,485 against 701), and Stage 3 compares ways of keeping them from crowding out library code. Include a handful of questions whose answer is in the tests (for example "which tests cover dependency overrides?", "how do I test a WebSocket route?"), labeled so results can be split by "answer is in tests" versus "answer is in library or docs". Without them, leaving tests out of search would look free.

## Done when
The dataset is versioned in the repo and in Langfuse.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
