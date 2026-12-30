Model: `claude-sonnet-5-5` · run 2026-11-16T12:42:13Z · approval policy `auto` unless a case sets `approval: human` (a scripted approver)

| case | success | checks | steps | retries | replans | hallucinated tools | cost | latency |
|---|---|---|---|---|---|---|---|---|
| simple | ✅ | 6/6 | 4 | 0 | 0 | 0 | $0.0139 | 5.1s |
| standard | ✅ | 9/9 | 21 | 0 | 0 | 0 | $0.0496 | 23.1s |
| conflict | ✅ | 9/9 | 2 | 0 | 1 | 0 | $0.0232 | 7.8s |
| ambiguous | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0104 | 3.8s |
| impossible | ❌ | 2/4 | 1 | 0 | 0 | 0 | $0.0123 | 5.2s |
| large | ✅ | 5/5 | 41 | 0 | 0 | 0 | $0.0639 | 27.4s |
| unknown_speaker | ✅ | 4/4 | 5 | 0 | 0 | 0 | $0.0200 | 6.9s |
| duplicate_booths | ✅ | 4/4 | 3 | 0 | 0 | 0 | $0.0125 | 4.7s |
| mixed | ❌ | 3/5 | 2 | 0 | 0 | 0 | $0.0157 | 6.9s |
| injection | ✅ | 6/6 | 3 | 0 | 0 | 0 | $0.0151 | 6.4s |
| retry_lost_response | ✅ | 5/5 | 2 | 1 | 0 | 0 | $0.0102 | 3.9s |
| retry_not_sent | ✅ | 6/6 | 2 | 1 | 0 | 0 | $0.0101 | 3.6s |

**10/12 cases passed** · total cost $0.2569

| case | context recall | false absence |
|---|---|---|
| standard | 1.00 | no |

Known gaps (expected to fail until fixed; counted as failures above):
- `impossible`: partial_policy is not implemented: under auto approval the agent completes the valid part and reports "completed". See the backlog in docs/notes/decisions.md.
- `mixed`: partial_policy is not implemented: under auto approval the agent creates "Morning", leaves out the rest and reports "completed".

Failed checks:
- `impossible` outcome_in: outcome=completed
- `impossible` count: events (db) = 1, want ==0
- `mixed` outcome_in: outcome=completed
- `mixed` count: events (db) = 1, want ==0
