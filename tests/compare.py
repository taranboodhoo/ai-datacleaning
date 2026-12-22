"""Compare engine output with the hand-cleaned reference, cell by cell."""
import sys
import pandas as pd

def compare(auto_path, manual_path):
    a = pd.read_csv(auto_path, dtype=str, keep_default_na=False)
    m = pd.read_csv(manual_path, dtype=str, keep_default_na=False)
    m = m[m.apply(lambda r: any(v.strip() for v in r), axis=1)].reset_index(drop=True)
    common = [c for c in m.columns if c in a.columns]
    diffs = []
    if len(a) != len(m):
        print(f"row count differs: auto {len(a)} vs manual {len(m)}")
    for i in range(min(len(a), len(m))):
        for c in common:
            if a.at[i, c].strip() != m.at[i, c].strip():
                diffs.append((i + 1, c, m.at[i, c], a.at[i, c]))
    total = min(len(a), len(m)) * len(common)
    return diffs, total, [c for c in m.columns if c not in a.columns], [c for c in a.columns if c not in m.columns]

if __name__ == "__main__":
    diffs, total, missing, added = compare(sys.argv[1], sys.argv[2])
    print(f"{total - len(diffs)}/{total} cells identical on shared columns")
    print("manual-only columns:", missing); print("engine-only columns:", added)
    for d in diffs: print(d)
