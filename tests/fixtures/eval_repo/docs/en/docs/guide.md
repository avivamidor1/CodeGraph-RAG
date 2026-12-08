# Guide { #guide }

This page explains how the tiny library works, so the evaluation tests have a doc section to point at.

## Work { #work }

The work function adds one to its argument and returns the result. The helper calls it through an inner function, and the base class calls the helper when it runs.

## Describe { #describe }

Call `describe()` to turn a number into a short phrase for your logs. It says whether the number is negative, zero or positive, and it reports the successor that `work()` computes for it, so the two functions always agree. Negative numbers are described before zero, and zero before positive numbers, because the checks run in that order.

Use it in log messages and error reports. The phrase is plain text, so it is safe to put in a JSON log field without escaping, and it never raises for an integer input.
