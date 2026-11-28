# runtime

- `proc.run()` is the only subprocess runner. `lanes.py` is the only place that creates executors.
- `net.py` owns retry and backoff, and `pacing.py` owns the download gap and the circuit breaker. Do not lower the pacing defaults.
- `progress.py` redacts keys and cookie values from every log line.
