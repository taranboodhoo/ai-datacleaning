"""Command line: clean one or more raw files with a source profile.

    python cli.py client_export_1.xlsx client_export_2.csv -o output
"""
import argparse
import sys

from ingest import clean_files, write_outputs


def main(argv=None):
    ap = argparse.ArgumentParser(description="Clean raw client data into the WealthAI import format")
    ap.add_argument("files", nargs="+", help="raw CSV/Excel files (any extension)")
    ap.add_argument("-p", "--profile", default="client_prospects", help="profile name or YAML path")
    ap.add_argument("-o", "--out", default="output", help="output folder")
    ap.add_argument("--stem", default="prospects", help="output file name prefix")
    a = ap.parse_args(argv)

    result = clean_files(a.files, a.profile)
    paths = write_outputs(result, a.out, a.stem)
    s = result.stats
    print(f"{s['rows_in']} rows in -> {s['rows_out']} rows out "
          f"({s['possible_duplicates']} rows flagged as possible duplicates), {s['cells_changed']} cells changed")
    print(f"{s['errors']} errors, {s['warnings']} warnings -> "
          f"{'READY TO IMPORT' if result.can_import else 'FIX ERRORS BEFORE IMPORT'}")
    for k, p in paths.items():
        print(f"  {k}: {p}")
    return 0 if result.can_import else 2


if __name__ == "__main__":
    sys.exit(main())
