# runtime

- `proc.run()` is the only subprocess runner. `lanes.py` is the only place that creates executors.
- `lanes.Flow` is the only streaming mechanism: stages with worker limits and a bounded hand-off. A job takes the next stage's slot before it leaves the current one; keep that order, it is the backpressure.
- `net.py` owns retry and backoff, and `pacing.py` owns the download gap and the circuit breaker. Do not lower the pacing defaults.
- `progress.py` redacts keys and cookie values from every log line.
