#!/usr/bin/env bash
# Print "skip" when the benchmark switch BENCH_NO_LEARNING_CAPTURE is set (non-empty, not 0), else "run".
# Benchmark runs set the switch so the learning-capture tail never starts capture-learning.
if [[ -n "${BENCH_NO_LEARNING_CAPTURE:-}" && "${BENCH_NO_LEARNING_CAPTURE}" != "0" ]]; then echo skip; else echo run; fi
