# Tickets

One file per slice. Each file has a `depends_on:` header line. Scope and "done when" come from the design's
development plan.

## 0.1 dependency graph

```mermaid
flowchart LR
  T1[1] --> T1b[1b] --> T2[2]
  T2 --> T3[3] --> T4[4] --> T4b[4b] --> T4c[4c]
  T4c --> T6
  T4c --> T13[13 after 0.1]
  T2 --> T2b[2b]
  T4 --> T2b
  T2b --> T5[5]
  T4 --> T5
  T2 --> T8[8]
  T2 --> T9b[9b]
  T2 --> T12[12]
  T4 --> T6[6]
  T5 --> T6
  T5 --> T7[7]
  T6 --> T7
  T4 --> T9[9]
  T5 --> T9
  T6 --> T9
  T7 --> T9
  T8 --> T9
  T9b --> T9
  T7 --> T10[10]
  T9 --> T10
  T10 --> T11[11]
```

| Ticket | Depends on |
| --- | --- |
| 1 | none |
| 1b | 1 |
| 2 | 1b |
| 3 | 2 |
| 4 | 3 |
| 4b | 4 |
| 4c | 4b |
| 4d | 4c |
| 2b | 2, 4 |
| 5 | 2b, 4 |
| 6 | 4, 4c, 5 |
| 7 | 5, 6 |
| 8 | 2 |
| 9b | 2 |
| 9 | 4, 5, 6, 7, 8, 9b |
| 10 | 7, 9 |
| 11 | 10 |
| 12 | 2 |
| 13 (after 0.1) | 4c |

Ticket 5's notes list imports from slices 4 and 6 in the old analysis code. Ticket 2b settles the slice 6 half: the
shared readers move to `home.py` and `readers.py`, so 5 no longer needs 6.
