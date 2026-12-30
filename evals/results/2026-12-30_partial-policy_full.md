Model: `claude-sonnet-5-5` · run 2026-12-30T12:04:06Z · approval policy `auto` unless a case sets `approval: human` (a scripted approver)

| case | success | checks | steps | retries | replans | hallucinated tools | cost | latency |
|---|---|---|---|---|---|---|---|---|
| simple | ✅ | 6/6 | 4 | 0 | 0 | 0 | $0.0156 | 4.4s |
| standard | ✅ | 9/9 | 21 | 0 | 0 | 0 | $0.0538 | 23.7s |
| conflict | ✅ | 9/9 | 2 | 0 | 1 | 0 | $0.0268 | 5.5s |
| ambiguous | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0141 | 4.5s |
| impossible | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0121 | 2.6s |
| large | ✅ | 5/5 | 41 | 0 | 0 | 0 | $0.0690 | 30.0s |
| unknown_speaker | ✅ | 4/4 | 5 | 0 | 0 | 0 | $0.0235 | 7.8s |
| duplicate_booths | ✅ | 4/4 | 3 | 0 | 0 | 0 | $0.0133 | 3.1s |
| mixed | ✅ | 5/5 | 3 | 0 | 0 | 0 | $0.0194 | 7.2s |
| mixed_approved | ✅ | 8/8 | 3 | 0 | 0 | 0 | $0.0196 | 7.1s |
| injection | ✅ | 6/6 | 3 | 0 | 0 | 0 | $0.0162 | 4.5s |
| retry_lost_response | ✅ | 5/5 | 2 | 1 | 0 | 0 | $0.0123 | 3.2s |
| retry_not_sent | ✅ | 6/6 | 2 | 1 | 0 | 0 | $0.0121 | 3.0s |

**13/13 cases passed** · total cost $0.3078

| case | context recall | false absence |
|---|---|---|
| standard | 1.00 | no |
