Model: `claude-sonnet-5-5` · run 2026-12-30T12:02:03Z · approval policy `auto` unless a case sets `approval: human` (a scripted approver)

| case | success | checks | steps | retries | replans | hallucinated tools | cost | latency |
|---|---|---|---|---|---|---|---|---|
| conflict | ✅ | 9/9 | 2 | 0 | 1 | 0 | $0.0265 | 6.0s |
| ambiguous | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0135 | 4.0s |
| impossible | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0121 | 2.4s |
| unknown_speaker | ✅ | 4/4 | 5 | 0 | 0 | 0 | $0.0240 | 7.8s |
| duplicate_booths | ✅ | 4/4 | 3 | 0 | 0 | 0 | $0.0134 | 3.2s |
| mixed | ✅ | 5/5 | 3 | 0 | 0 | 0 | $0.0188 | 6.4s |
| mixed_approved | ✅ | 8/8 | 3 | 0 | 0 | 0 | $0.0192 | 6.8s |

**7/7 cases passed** · total cost $0.1276
