# Reports: the plan

Three steps, built one after the other.

1. **CSV.** `report <file> --csv` prints a `category,total` header line, then one line per category with two decimals.
2. **Month.** `report <file> --month 2026-11` counts that month's rows only, in the table and with `--csv`. A month with
   no rows prints nothing and exits 0; anything that isn't `YYYY-MM` prints the usage line and exits 2. Tests: a month
   with rows, one without, a malformed one, and `--csv` together with `--month`.
3. **Year.** `report <file> --by-year` prints one table per year, oldest first, under a line with the year.
