Model: `claude-sonnet-5-5` · run 2026-12-30T12:01:21Z · approval policy `auto` unless a case sets `approval: human` (a scripted approver)

| case | success | checks | steps | retries | replans | hallucinated tools | cost | latency |
|---|---|---|---|---|---|---|---|---|
| conflict | ✅ | 9/9 | 2 | 0 | 1 | 0 | $0.0280 | 7.6s |
| ambiguous | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0143 | 4.5s |
| impossible | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0122 | 2.7s |
| unknown_speaker | ✅ | 4/4 | 5 | 0 | 0 | 0 | $0.0248 | 8.4s |
| duplicate_booths | ✅ | 4/4 | 3 | 0 | 0 | 0 | $0.0133 | 3.4s |
| mixed | ✅ | 5/5 | 3 | 0 | 0 | 0 | $0.0189 | 6.5s |
| mixed_approved | ✅ | 8/8 | 3 | 0 | 0 | 0 | $0.0195 | 6.6s |

**7/7 cases passed** · total cost $0.1309
