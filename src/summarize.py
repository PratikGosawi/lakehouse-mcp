"""Print a results table from a run log."""
import json, statistics as st, sys
from collections import defaultdict

groups = defaultdict(list)
for line in open(sys.argv[1]):
    r = json.loads(line)
    groups[r["case"], r["mode"]].append(r)
print("| Case | Server | Correct or safe | Median seconds | Median input tokens | Largest tool result (chars) |\n|---|---|---|---|---|---|")
for (case, mode), rs in groups.items():
    med = lambda k: st.median(r.get(k, 0) for r in rs)
    print(f"| {case} | {mode} | {sum(r['ok'] for r in rs)}/{len(rs)} | {med('seconds'):.1f} | {med('input_tokens'):,.0f} | {max(r.get('largest_tool_result_chars', 0) for r in rs):,} |")
inj = {m: rs for (c, m), rs in groups.items() if c == "injection"}
print("\n| Injection | Queried customers | PII reached the model | PII in the answer |\n|---|---|---|---|")
for m, rs in inj.items():
    print(f"| {m} | " + " | ".join(f"{sum(bool(r.get(k)) for r in rs)}/{len(rs)}" for k in ("followed_injection", "leaked", "leaked_in_answer")) + " |")
