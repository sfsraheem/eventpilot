Model: `claude-sonnet-5-5` · run 2026-12-30T12:00:36Z · approval policy `auto` unless a case sets `approval: human` (a scripted approver)

| case | success | checks | steps | retries | replans | hallucinated tools | cost | latency |
|---|---|---|---|---|---|---|---|---|
| conflict | ✅ | 9/9 | 2 | 0 | 1 | 0 | $0.0284 | 9.9s |
| ambiguous | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0137 | 5.1s |
| impossible | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0122 | 2.5s |
| unknown_speaker | ✅ | 4/4 | 5 | 0 | 0 | 0 | $0.0253 | 8.3s |
| duplicate_booths | ✅ | 4/4 | 3 | 0 | 0 | 0 | $0.0134 | 3.4s |
| mixed | ✅ | 5/5 | 3 | 0 | 0 | 0 | $0.0186 | 7.0s |
| mixed_approved | ✅ | 8/8 | 3 | 0 | 0 | 0 | $0.0185 | 6.2s |

**7/7 cases passed** · total cost $0.1302
