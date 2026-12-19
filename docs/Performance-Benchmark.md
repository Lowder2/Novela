# Novela offline performance benchmark

Ran `.\.venv\Scripts\python.exe benchmark_novela.py` against `a388a20` on Windows with Python 3.11.3 and `httpx2` installed in a temporary folder. The script used synthetic novels with 100 Story Bible entries each. Values are medians of nine warm runs, in milliseconds, except for manuscript reads.

| Chapters | Chapter | Documents | Runs | Chapter load group | Manuscript reads per group | Suggestions | Group with experimental parse cache |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 20 | 13.9 | 79.8 | 12.7 | 105.8 | 60 | 90.0 | 77.1 |
| 80 | 48.0 | 135.0 | 44.1 | 213.4 | 240 | 117.3 | 116.1 |
| 100 | 50.4 | 135.7 | 52.9 | 233.8 | 300 | 128.9 | 130.0 |

The documents request took the most time in the load group. At 100 chapters, the three requests together read 300 manuscript files. The experimental cache reuses parsed Markdown after reading the files and reduced the group median by 44% at that size. The benchmark exercised the local backend and made zero provider calls.

The extra probes confirmed that `status: locked` blocks saves, and found that `status: lock` permits saves. A reorder that moved a reference into the future caused preview to reject it with HTTP 422. The reorder left the review list empty. Follow-up work can validate chapter status values and reduce duplicate workspace reads, then repeat the benchmark.
